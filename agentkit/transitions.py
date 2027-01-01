"""A run's record between steps: the words it carries and when they move.

The state words a record holds (`going`, `unfinished`, `queued`, `delivery`), the
history a run starts and finishes with the sizes of its change, the pass a review
saved and when it is void, the parks (exhausted, errored, waiting on a conflict)
with their retry ladders, which run supersedes another, and the rounds a change has
spent across its runs and may still spend.
"""

from bisect import bisect_left
from collections import Counter
import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import time
from itertools import accumulate
from pathlib import Path

from . import config, gitcall, hand_in, history, host, record as run_record, task as taskfile, turns


RESUME_VISIBLE = 3600           # ak run status shows a mid-turn resume notice for this long


TURN_ROLES = ("executor", "fixer", "reviewer")   # the steps that are a model's turn to continue


def stall_summary(state):
    """`stalled 2× (done-when: bash tests/smoke.sh), recovered` for a running run with stalls."""
    stalls = state.get("stalls") or []
    if state.get("state") != "running" or not stalls:
        return ""
    step = (stalls[-1].get("step") or "").strip()
    return f"stalled {len(stalls)}× ({step}), recovered" if step else f"stalled {len(stalls)}×, recovered"


def review_providers(cfg, executor, reviewer):
    """The (executor, reviewer) providers."""
    executed = config.model(cfg, executor) if executor else None
    reviewed = config.model(cfg, reviewer)
    return (executed["provider"] if executed else None), reviewed["provider"]


def review_pass(state, cfg, ended=False):
    """A PASS needs commit verification and, when enabled, eligible review evidence.

    Judged by today's marks, which the run's next step runs under; `ended` reads the run as
    it ended instead (`delivery`, `job.job_classify`)."""
    evidence = state.get("review")
    if state.get("verdict") != "PASS" or not isinstance(evidence, dict):
        return False
    if state.get("repo") and not all(evidence.get(key) for key in ("head_sha", "tree_sha")):
        return False
    if run_record.no_review(state):
        return (evidence.get("no_review") is True and evidence.get("done_when") is True
                and evidence.get("verdict") == "PASS" and evidence.get("returncode") == 0
                and evidence.get("executor") == state.get("executor")
                and evidence.get("reviewer") is None)
    if (evidence.get("returncode") != 0 or evidence.get("verdict") != "PASS"
            # a reviewed PR whose repository declares no suite ran nothing: None, not True
            or not (evidence.get("done_when") is True
                    or (state.get("review_pr") and evidence.get("done_when", False) is None))
            or evidence.get("executor") != state.get("executor")
            or not evidence.get("reviewer") or evidence["reviewer"] != state.get("reviewer")
            or not evidence.get("reviewer_provider")):
        return False
    if not state.get("executor"):
        if not state.get("review_pr") or evidence.get("executor_provider") is not None:
            return False
    elif not evidence.get("executor_provider"):
        return False
    own = state.get("own_orchestrator") if state.get("own_pr") else None
    if state.get("own_pr") and not own:
        return False

    def judged(mark):
        # Read as it ended, a mark a loaded config no longer defines, renamed or removed since,
        # has nothing to be compared with: what the evidence recorded at review stands for it.
        # report_config's stand-in for a config that will not load defines no mark, so there
        # none is known gone.
        return mark and not (ended and cfg["models"] and mark not in cfg["models"])

    try:
        if any(judged(mark) and config.model(cfg, mark)["provider"] != recorded
               for mark, recorded in ((state.get("executor"), evidence.get("executor_provider")),
                                      (state["reviewer"], evidence["reviewer_provider"]))):
            return False
        if judged(own):
            config.model(cfg, own)      # still defined, it still resolves
    except config.Error:
        return False
    return True


def invalidate_saved_pass(state, cfg, log):
    """Recover old verdicts by reviewing the saved work, even if its task rounds are spent.

    Never a line member's: erased there, the review was read by the member's own delivery and by
    the lander's check of every member, which both stopped (17 Nov 2026).  Its resume takes it
    out of the line first (`leaves_line`)."""
    if (state.get("verdict") != "PASS"
            or (isinstance(wait := state.get("waiting_on"), dict) and wait.get("line"))
            or review_pass(state, cfg)):
        return
    log("WARN saved PASS lacks eligible review or commit verification evidence; reviewing again")
    entries = state["round_summaries"]
    rnd = len(entries) + 1
    state.update(verdict=None, review=None,
                 review_pending={"round": rnd, "summary": entries[-1]["summary"] if entries else ""},
                 rounds=max(state["rounds"], rnd))


def leaves_line(state, cfg):
    """Whether a line member's saved PASS no longer stands, and it left its line: its place was
    the reviewed commit's.  Its rounds review the saved work again (`invalidate_saved_pass`) and
    it joins the line anew.  So does a green delivery whose review an older ak erased in the line:
    its delivery and the lander's stacks read that review, and its rounds resume the pending one.
    A member under a landing fix waits there without one."""
    from . import land  # here, not at the top: it reaches transitions
    wait = state.get("waiting_on")
    if (not isinstance(wait, dict) or not wait.get("line") or review_pass(state, cfg)
            or (state.get("verdict") != "PASS"
                and not (land.green_delivery(wait) and state.get("review") is None))):
        return False
    del state["waiting_on"]
    return True


def delivered(state):
    """Whether the run delivered its change: merged, or found it not needed."""
    return bool(state.get("merged") or state.get("state") == "not_needed")


def stands_on_dependency(state):
    """Why a record from before `after:` went cannot go on, or "" when it can.

    Its branch was to be cut from, or still stands on, a dependency's passed tip: the
    reviewed diff leaves that dependency's commits out, so landing would deliver them
    unreviewed, and replaying them after the dependency's squash conflicts.  Once
    integrated onto the target the branch stands on its own commits and goes on.
    """
    after = state.get("from_pass")
    if not isinstance(after, dict) or state.get("base_sha") not in (None, after.get("tip")):
        return ""
    dep, branch = after.get("task"), state.get("branch")
    if not branch:
        # never started: there is no branch to go on from, only the task to launch again
        return (f"this run was to start from {dep}'s passed work, which `after:` no longer "
                f"waits for; once that has merged, launch its task again")
    return (f"this branch stands on {dep}'s passed work, which `after:` no longer "
            f"waits for; once that has merged, relaunch with `from: {branch}`")


# What ak's own launches leave on a record, and the kind each makes the run; no other run has one
OWN_LAUNCHES = {"repair": "repair", "split_suite": "split", "followup": "follow-up", "night": "night"}


def run_kind(state):
    """The launch origin a history row keeps after its run record is collected."""
    for field, kind in OWN_LAUNCHES.items():
        if state.get(field):
            return kind
    if state.get("review_pr"):
        return "seat PR" if state.get("own_pr") else "PR"
    return "task"


def history_start(state, log=None):
    """Publish the launch receipt without making SQLite part of run correctness.

    A test suite's run -- launched under the suites' notify sink, which run.json keeps -- is
    never recorded: every later write finds no row.  The row names the model the launching
    seat's orchestrator runs, its harness and model id, and the effort the receipt ran that
    model at orchestrating.
    """
    if state.get("notify_sink"):
        return
    session = run_session(state)
    orchestrator = state.get("launched_orchestrator")
    if orchestrator is None and state.get("own_pr"):
        orchestrator = state.get("own_orchestrator")
    if orchestrator is None and session:
        record = config.session_records().get(session)
        orchestrator = record.get("orchestrator") if record else None
    if isinstance(orchestrator, str):
        try:
            orchestrator.encode()     # SQLite rejects lone surrogates, dropping the whole row
        except UnicodeEncodeError:
            orchestrator = None
    elif not (isinstance(orchestrator, int) and not isinstance(orchestrator, bool)
              and -(1 << 63) <= orchestrator < (1 << 63)):
        orchestrator = None
    orchestrator_harness, orchestrator_model = config.launched_model(state, orchestrator)
    history.start_run(state.get("run_id"), repo=state.get("repo"),
                      executor=state.get("executor"), reviewer=state.get("reviewer"),
                      rounds_used=len(state.get("round_summaries") or []),
                      started_at=state.get("started_at"),
                      session=session, task_words=state.get("task_words"),
                      task_points=state.get("task_points"),
                      task_checks=state.get("task_checks"),
                      orchestrator=orchestrator,
                      orchestrator_effort=config.launched_effort(state, orchestrator,
                                                                 "orchestrator"),
                      orchestrator_harness=orchestrator_harness,
                      orchestrator_model=orchestrator_model,
                      change=change_name(state), kind=run_kind(state),
                      plan_line=state.get("plan_line"), no_review=int(run_record.no_review(state)),
                      policy=state.get("policy"), log=log)


def changed_files(state):
    """Files the run changed against its base, or None when that cannot be read.

    Best effort for the history row: a scratch run has no base. A worktree that is
    gone -- collected on delivery, or never built -- is diffed from the record
    instead: the delivery sha, else the reviewed head, names the same tip the
    worktree's HEAD held, and the objects outlive the branch that pointed at them.
    """
    try:
        wt, base = state.get("worktree"), state.get("base_sha")
        if not wt or not base:
            return None
        if Path(wt).is_dir():
            out = gitcall.git(Path(wt), "diff", "--name-only", "-z", "--no-renames",
                      f"{base}...HEAD", check=False, env=gitcall.base_env(wt))
        else:
            review = state.get("review")
            tip = state.get("delivery_sha") or (review.get("head_sha") if isinstance(review, dict)
                                                else None)
            repo = state.get("repo")
            if not tip or not repo:
                return None
            out = gitcall.git(Path(repo), "diff", "--name-only", "-z", "--no-renames",
                      f"{base}...{tip}", check=False, env=gitcall.base_env(repo))
    except (config.Error, OSError, ValueError, TypeError, AttributeError):
        return None
    return [found for found in out.split("\0") if found]


def diff_lines(repo, base, head="HEAD", added_only=False):
    """Added plus deleted text lines, excluding files Git marks linguist-generated; with
    `added_only`, the added lines alone, what a reviewer reads: nothing deleted counts.

    The diff runs from where `head` left `base`, the target it lands on, and every file reads
    its attributes at `base`, so a change cannot leave its own lines out by marking them
    generated: a path is marked by a change of its own that lands first.  NUL records
    preserve unusual filenames and rename pairs.
    """
    env = gitcall.base_env(repo)
    total = 0
    for selector in ("d", *(() if added_only else ("D",))):
        parts = iter(gitcall.git(repo, "diff", "--numstat", "-z", "--find-renames",
                         f"--diff-filter={selector}", f"{base}...{head}", env=env).split("\0"))
        changes = []
        for entry in parts:
            if not entry:
                continue
            added, deleted, name = entry.split("\t", 2)
            if not name:
                next(parts)  # the old name; a renamed file counts under its new one
                name = next(parts)
            if added != "-":
                changes.append((name, int(added) if added_only else int(added) + int(deleted)))
        generated = _marked(repo, base, [name for name, _ in changes], "linguist-generated",
                            env=env)
        total += sum(lines for name, lines in changes if name not in generated)
    return total


def size_base(state):
    """What a run's size is counted against (`diff_lines`): the target's tip it recorded, whose
    attributes say which files are generated, else its base, for a run that recorded none."""
    return state.get("target_sha") or state.get("base_sha")


def checks_only(repo, target, head="HEAD"):
    """Whether every path the change from `target`, the commit it lands on, to `head` touches, a
    renamed file under both its names, is marked `ak-checks-only` at `target`, as `diff_lines`
    reads linguist-generated, so a change cannot mark its own paths, nor a branch it starts
    from mark them for the target: such a change lands on its checks with no review
    (`roundloop.review`).  One whose diff git cannot read is reviewed."""
    env = gitcall.base_env(repo)
    # `gitcall.git()` strips whitespace, and with it the space a first name can start with
    code, out, _ = gitcall.tool_run(["git", "-C", str(repo), "diff", "--name-only", "-z",
                                     "--no-renames", f"{target}...{head}"], env=env)
    names = set(out.split("\0")) - {""} if code == 0 else set()
    return bool(names) and _marked(repo, target, sorted(names), "ak-checks-only", env=env) == names


def _marked(repo, source, names, attribute, *, env=None):
    """Which of `names` Git marks `attribute` in `source`'s tree."""
    if not names:
        return set()
    env = gitcall.base_env(repo) if env is None else env
    # Older Git has no check-attr --source; a private index reads the same tree, in the process's
    # own temporary directory: a worker's box, where `ak hand-in` counts too, writes nowhere else.
    attrs = []
    with tempfile.TemporaryDirectory() as tmp:
        index = {**env, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        gitcall.git(repo, "read-tree", source, env=index)
        # a thousand at a time: a change can touch more paths than one command line holds
        for start in range(0, len(names), 1000):
            attrs += gitcall.git(repo, "check-attr", "--cached", "-z", attribute, "--",
                                 *names[start:start + 1000], env=index).split("\0")[2::3]
    if len(attrs) != len(names):
        raise config.Error(f"git did not report {attribute} attributes for the diff")
    return {name for name, attr in zip(names, attrs) if attr.lower() in ("set", "true")}


MOVED_BLOCK = 20    # alphanumeric characters a moved block holds at least, as git's own
                    # moved-line detection (--color-moved) asks before it calls lines moved


def first_review_refusal(what, lines, ceiling, carried=0):
    """One sentence when `what` (a pull request, a task's change) adds more lines than a first
    review takes at once (`config.policy`'s `executor_lines`), else None: `lines` as `diff_lines`
    counts the added ones, less `carried`, the ones `carried_lines` found moved unchanged from
    lines the diff deletes -- what a reviewer reads; nothing deleted counts."""
    if ceiling == "no limit" or lines - carried <= ceiling:
        return None
    moved = f", {carried} of them moved unchanged from lines it deletes" if carried else ""
    return (f"{what} adds {lines} lines{moved} (generated files aside; deletions never "
            f"count): a first review takes at most {ceiling}; split it")


def carried_lines(repo, base, head="HEAD"):
    """Added lines a reviewer need not read: the blocks moved unchanged, whitespace aside, from
    lines the same diff deletes -- a run of added lines reading as a run of deleted lines of one
    file, each deleted line paired once, the block holding at least MOVED_BLOCK alphanumeric
    characters -- so a new blank line or brace that reads as a deleted one is not moved, and a
    module split across files adds what its new lines come to.  Generated files are left out,
    as `diff_lines` leaves them out."""
    return reviewed_lines(repo, base, head)[1]


def seat_lines(repo, target, head, limit):
    """(the added lines a seat's change has its first review read, whether they are more than
    `limit`, `config.policy`'s `orchestrator_lines`: at most that many, or "no limit"), counted
    from where `head` left `target`, the tip it lands on: `diff_lines`' added lines less
    `carried_lines`.  0 is a seat that builds nothing, so a change adding no line is too much
    there as well.  The review gate (`run.own_pr_first_review`) and the gh shim's word at
    `gh pr create` (`guard.pr_create_refusal`) both ask here, so the two never disagree."""
    read = diff_lines(repo, target, head, added_only=True) - carried_lines(repo, target, head)
    return read, limit == 0 or (limit != "no limit" and read > limit)


def reviewed_lines(repo, base, head="HEAD", majority_of=None, diff=None):
    """(the lines a diff adds that a reviewer reads, each as its text with whitespace collapsed,
    counted; how many added lines it carries, `carried_lines`): every added line, generated
    files aside, as `diff_lines` counts them, less the carried ones, so what two pull requests
    share and each one's size are read off the same lines.  With `majority_of`, another change's
    lines counted alike, None where the diff cannot add more than half of them.  `diff` is that
    patch where the caller holds it (`_review_patches`)."""
    if diff is None:
        # a submodule reads as its commit line: diff_lines never counts its insides
        diff = gitcall.git(repo, *gitcall.patch_args("diff", f"{base}...{head}"), check=False,
                           env=gitcall.base_env(repo))
    added, deleted = {}, {}
    for old, new, lines in gitcall.patch_files(diff):
        if new:
            added[new] = [" ".join(line[1:].split()) for line in lines if line[:1] == "+"]
        if old:
            deleted[old] = [" ".join(line[1:].split()) for line in lines if line[:1] == "-"]
    if majority_of is not None:
        # generated files and moves only take lines away: short of a majority with them, short without
        shared = majority_of & Counter(line for lines in added.values() for line in lines
                                       if line in majority_of)
        if shared.total() * 2 <= majority_of.total():
            return None
    generated = _marked(repo, base, sorted(added.keys() | deleted.keys()), "linguist-generated")
    gone = {name: lines for name, lines in deleted.items() if name not in generated}
    # each deleted position is indexed by the run of lines from it that first reaches
    # MOVED_BLOCK alphanumerics: an added line starting no such run (a lone brace, a blank)
    # matches nothing, and an added block takes the first deleted block under its key not yet
    # paired, each key's list consumed in order, so the walk grows with the diff's size, never
    # with its copies squared
    where = {}
    for name, lines in gone.items():
        for at, key in enumerate(_windows(lines)):
            if key:
                where.setdefault(key, []).append((name, at))
    used = {name: set() for name in gone}
    cursor = {}     # how far each key's deleted positions are consumed
    read, carried = Counter(), 0
    for name, lines in added.items():
        if name in generated:
            continue
        keys = _windows(lines)
        i = 0
        while i < len(lines):
            key, length = keys[i], 0
            candidates = where.get(key, ()) if key else ()
            at = cursor.get(key, 0)
            while at < len(candidates):
                file, start = candidates[at]
                source, held, length = gone[file], used[file], 0
                while (i + length < len(lines) and start + length < len(source)
                       and start + length not in held
                       and source[start + length] == lines[i + length]):
                    length += 1
                at += 1
                if length >= len(key):
                    used[file].update(range(start, start + length))
                    break
                length = 0      # a deleted block paired already, or cut by one: never again
            if key:
                cursor[key] = at
            if length:
                carried += length
                i += length
            else:
                read[lines[i]] += 1
                i += 1
    return read, carried


REPLACED_WITHIN = 14 * 86400    # a pull request that failed at its budget this long ago still
                                # charges the one that re-adds its lines


def budget_failed_reviews(repo, budget, exclude=None):
    """The pull requests of that repository whose review spent the budget, counted
    across their runs as `rounds_spent_elsewhere` counts them, none of which merged, as
    (url, `size_base`, head, the rounds spent on it) of the runs of them that ended `fail` within
    `REPLACED_WITHIN`, each once: what a replacement inherits rounds from.  The run itself (`exclude`) counts for
    nothing.  One pass over the records: a launch reads thousands of them."""
    found, merged, spent = {}, set(), Counter()

    def count(state):
        keys = pr_keys(state)
        rounds = rounds_spent(state)
        for key in keys:
            spent[key] += rounds
        if state.get("merged"):
            merged.update(keys)

    others = []
    for run_dir, named in run_record.named_runs(exclude):
        if named and named.get("state") in run_record.ENDED and not (
                named.get("state") == "fail" and named.get("review_pr")):
            others.append((run_dir, named))
            continue
        if not (state := run_record.read_state(Path(run_dir))):
            continue
        count(state)
        if (not state.get("merged") and state.get("review_pr") and state.get("state") == "fail"
                and same_repo(state.get("repo"), repo) and size_base(state) and state.get("head_sha")
                and time.time() - (state.get("finished_at") or 0) <= REPLACED_WITHIN):
            key = pr_key(state["review_pr"])
            found.setdefault((key, size_base(state), state["head_sha"]),
                             (state["review_pr"], size_base(state), state["head_sha"]))

    # A task run or a different review can have spent rounds or merged that PR.
    if found:
        needed = {key for key, _, _ in found}
        for run_dir, named in others:
            if not needed.isdisjoint(pr_keys(named)) and (state := run_record.read_state(Path(run_dir))):
                count(state)
    return [(*failed, spent[key]) for (key, _, _), failed in found.items()
            if key not in merged and spent[key] >= budget]


FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PATCH_BATCH = 12        # patches one Git process is asked for: what is held in memory at once, and
                        # the fewest worth the two calls that prepare a batch
WALK_CAP = 256          # commits followed from each side to where a branch left its base


def _review_commits(repo, failed):
    """Full commit ids Git confirmed together. Anything else still gets its own check."""
    ids = {sha for _, base, head, _ in failed for sha in (base, head)
           if isinstance(sha, str) and FULL_ID.fullmatch(sha)}
    if not ids:
        return set()
    rows = gitcall.git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                       data="".join(sha + "\n" for sha in ids), check=False).splitlines()
    return {row.removesuffix(" commit") for row in rows if row.endswith(" commit")}


def _merge_bases(repo, failed, commits):
    """{(base, head): the commit `base...head` compares with} for the failed reviews whose patches
    Git can be asked for together: only where both sides reach it over single parents, so it is
    their one merge base.  Empty where a batch saves nothing or could print another patch."""
    pairs = [(base, head) for _, base, head, _ in failed if base in commits and head in commits]
    if len(pairs) < PATCH_BATCH:
        return {}
    tips = {sha for pair in pairs for sha in pair}
    try:
        # `diff` obeys settings `diff-tree` ignores, and the last two could change its headers
        names = gitcall.git(repo, "config", "--list", "--name-only", "-z")
        if not names.endswith("\0") or any(name.startswith(("diff.", "submodule.", "log.", "format."))
                                           for name in names.split("\0")):
            return {}
        rows = [row.split() for row in gitcall.git(
            repo, "rev-list", "--parents", f"--max-count={16 * len(tips)}", "--stdin",
            data="".join(sha + "\n" for sha in tips)).splitlines()]
    except gitcall.Stopped:
        raise
    except config.Error:
        return {}
    if not all(row and all(map(FULL_ID.fullmatch, row)) for row in rows):
        return {}
    parents = {sha: above for sha, *above in rows}

    def walk(sha):
        line = [sha]
        while len(line) < WALK_CAP and len(above := parents.get(line[-1], ())) == 1:
            line += above
        return line

    found = {}
    for base, head in pairs:
        behind = set(walk(base))
        if common := next((sha for sha in walk(head) if sha in behind), None):
            found[base, head] = common
    return found


def _review_patches(repo, failed, commits):
    """For each failed review in order, the patch `reviewed_lines` would ask Git for, read
    `PATCH_BATCH` at a time, or None where it has to ask itself."""
    bases = _merge_bases(repo, failed, commits)
    for start in range(0, len(failed), PATCH_BATCH):
        pairs = [(base, head) for _, base, head, _ in failed[start:start + PATCH_BATCH]]
        asked = [pair for pair in pairs if pair in bases]
        patches = {}
        if asked:
            try:
                # `diff-tree` reads attributes the checkout lacks from its index, `diff` only once a
                # submodule changed: no index here, and `--raw` names the patches to ask for alone
                with tempfile.TemporaryDirectory() as tmp:
                    _, *parts = gitcall.git(
                        repo, *gitcall.patch_args("diff-tree", "--stdin", "-r", "--always", "--raw",
                                                  "--ignore-submodules=none", "--pretty=format:%x00%H%x00"),
                        env={"GIT_INDEX_FILE": str(Path(tmp) / "absent")},
                        data="".join(f"{head} {bases[base, head]}\n" for base, head in asked)).split("\0")
            except gitcall.Stopped:
                raise
            except config.Error:
                parts = []
            # a NUL inside a patch adds a part, so the ids no longer line up
            if parts[::2] == [head for _, head in asked] and len(parts) == 2 * len(asked):
                for pair, part in zip(asked, parts[1::2]):
                    raw, _, patch = part.strip().partition("\n\n")
                    if "160000 " not in raw:    # a submodule's mode
                        patches[pair] = patch
        yield from map(patches.get, pairs)


def replacement_refusal(repo, base, head, number, counted, budget, exclude=None):
    """Why a pull request's first review is refused as a replacement, else None: more than half
    of the lines it adds that a reviewer reads (`reviewed_lines`) and that hold a letter or digit
    were added by a pull request whose review failed at the budget (`budget_failed_reviews`), and
    it is no real split of that one: its `counted` lines, as the size ceiling counts them, are
    more than half of that one's, counted alike.  It inherits the rounds that were spent, which
    is all of them.  A blank line or a lone brace, which any two changes share, charges nothing;
    a redesign adds lines of its own and passes; a split takes a part under half the failed
    one's size and passes.  A failed pull request whose commits git no longer holds is skipped:
    nothing to compare; a git that never answered stops the gate."""
    mine = Counter({text: n for text, n in reviewed_lines(repo, base, head)[0].items()
                    if any(map(str.isalnum, text))})
    if not mine:
        return None
    written, worst = sum(mine.values()), None
    failed = budget_failed_reviews(repo, budget, exclude)
    commits = _review_commits(repo, failed)
    for (url, their_base, their_head, spent), diff in zip(failed, _review_patches(repo, failed, commits)):
        if not all(sha in commits or gitcall.git(repo, "rev-parse", "--verify", "--quiet",
                                                f"{sha}^{{commit}}", check=False)
                   for sha in (their_base, their_head)):
            continue
        reviewed = reviewed_lines(repo, their_base, their_head, majority_of=mine, diff=diff)
        if reviewed is None:
            continue
        theirs = reviewed[0]
        shared, size = sum((mine & theirs).values()), sum(theirs.values())
        if shared * 2 > written and counted * 2 > size and (worst is None or shared > worst[1]):
            worst = (url, shared, size, spent)
    if worst is None:
        return None
    url, shared, size, spent = worst
    return (f"PR #{number} re-adds {shared} of its {written} lines holding a letter or digit from {url}, "
            f"whose review failed; {spent} review rounds were spent on it, and a replacement inherits them: "
            f"split it into parts under {size // 2 + 1} lines, or redesign it")


def _windows(lines):
    """For each position in `lines`, the run of lines from it that first holds MOVED_BLOCK
    alphanumeric characters, as a tuple, or None where the lines end first or the line itself
    holds no letter or digit: what a moved block starting there must read as, whole.  A run
    of punctuation-only lines (a maze, a banner, blank lines) builds no window of its own,
    however long it runs."""
    counts = [sum(map(str.isalnum, line)) for line in lines]     # no frame per character
    totals = list(accumulate(counts, initial=0))                 # alphanumerics before each line
    ends = [bisect_left(totals, before + MOVED_BLOCK) for before in totals[:-1]]
    return [tuple(lines[at:end]) if counts[at] and end <= len(lines) else None
            for at, end in enumerate(ends)]


def history_ending(state, cfg=None):
    """The ending a run's record holds, in `history.finish_run`'s terms: rounds unknown where
    it keeps none, never zero. Use the run's config when supplied; recovery loads it afresh."""
    from . import staffing
    pair = None
    if isinstance(state.get("review"), dict) and state["review"].get("reviewer"):
        try:
            cfg = config.load() if cfg is None else cfg
            executor, reviewer = staffing.review_pair(state)
            # even equal names must still be known; the record names providers, not labs
            executed, reviewed = (config.model(cfg, name)["provider"] for name in (executor, reviewer))
            pair = ("self" if staffing.same_model(cfg, executor, reviewer) else
                    "same provider" if executed == reviewed else "other provider")
        except config.Error:
            pass
    rounds = state.get("round_summaries")
    ending = {"repo": state.get("repo"), "executor": state.get("executor"),
              "reviewer": state.get("reviewer"), "review_pair": pair,
              "rounds_used": len(rounds) if isinstance(rounds, list) else None,
              "final_state": state.get("state"), "verdict": state.get("verdict"),
              "started_at": state.get("started_at"),
              "finished_at": state.get("finished_at") or time.time(),
              "session": run_session(state), "peak_rss_mb": state.get("peak_rss_mb"),
              "own_orchestrator": state.get("own_orchestrator"),
              "own_orchestrator_effort": state.get("own_orchestrator_effort"),
              **{key: state[key] for key in history.ROLE_FIELDS if key in state}}
    if state.get("merged") and (reds := state.get("landing_red_patches")):
        from . import roundloop
        wt = state.get("worktree")
        repo = wt if wt and Path(wt).is_dir() else state.get("repo")
        head = state.get("delivery_sha") or (state.get("review") or {}).get("head_sha")
        try:
            patch = (roundloop.patch_id(repo, state.get("base_sha"), head)
                     if repo and head and state.get("base_sha") else None)
        except gitcall.Stopped:
            patch = None
        # Only an unchanged patch proves a flake; failed git reads prove nothing.
        flakes = sum(bool(red) and red == patch for red in reds)
        ending.update(landing_breaks=len(reds) - flakes, landing_flakes=flakes)
    return ending


def history_finish(state, log=None, cfg=None):
    """Publish a terminal receipt and close the step this process was running, if any."""
    ending = history_ending(state, cfg)
    history.close_step(state.get("run_id"), ending["finished_at"], log=log)
    files = changed_files(state)
    # git is read from the run's worktree while it exists, else from its repository
    wt = state.get("worktree")
    try:
        present = bool(wt) and Path(wt).is_dir()
    except (OSError, TypeError):
        present = False
    repo = wt if present else state.get("repo")
    size, against = None, size_base(state)
    if state.get("merged") and against:
        try:
            review = state.get("review") or {}
            head = state.get("delivery_sha") or review.get("head_sha") or ("HEAD" if present else None)
            if repo and head:
                size = diff_lines(repo, against, head)
        except (config.Error, OSError, ValueError, TypeError, AttributeError, StopIteration):
            pass  # best-effort history must never change the merge's outcome
    # the AGENTS.md its workers were handed, measured as the ceiling measures it
    rules = None
    if repo and state.get("base_sha"):
        try:
            # no file, or a link, hands its workers no rules: 0, where a failed read stays unknown
            rules = len(gitcall.rules_bytes(repo, state["base_sha"]) or b"")
        except (config.Error, OSError, ValueError, TypeError):
            pass
    history.finish_run(state.get("run_id"), **ending,
                       task_files=json.dumps(files) if files is not None else None,
                       changed_lines=size, rules_bytes=rules, log=log)


def history_agree(log=None):
    """Bring each row history still holds running to the end its run reached: the ending its
    record saved, as `history_finish` publishes it (what git says aside), or `history.UNKNOWN`
    once its record is provably absent.  A row's own ending can be lost (a write that failed,
    a process killed before it), and nothing else would ever end it.  A run still going, or
    started again before the write, is left to end its row itself (`saved`)."""
    for run_id in history.running():
        run_dir = config.RUNS / run_id
        try:
            state = run_record.read_state(run_dir, strict=True)
        except OSError:
            continue
        if state and state.get("state") in run_record.ENDED:
            saved = (state["state"], state.get("finished_at"))
            history.finish_run(run_id, **history_ending(state), saved=saved, log=log)
        elif state is None and run_record.state_absent(run_dir):
            history.finish_run(run_id, final_state=history.UNKNOWN, saved=(None, None), log=log)


def history_role_tokens(run_id, role, out, log=None, cfg=None, model=None):
    """Copy token counts from where the model's harness keeps them, when it reports them at all.

    None of the turns reporting leaves the column unknown, never zero.  A model the config
    cannot place is read the default way, from its event log.
    """
    try:
        harness = config.model(cfg, model)["harness"] if cfg is not None and model else None
    except (config.Error, KeyError, TypeError, AttributeError):
        harness = None
    history.add_turn_tokens(run_id, role, turns.call_dirs(out), harness=harness, log=log)


def park_exhausted(state, exc):
    """Only a quota stop waits on a window, whether in a round or during delivery."""
    state["state"] = "exhausted"
    if exc:
        state["error"] = str(exc)
    if isinstance(exc, turns.QuotaDry):
        state["quota_dry"] = True
        if exc.back_round:
            # in the park's own write (`roundloop.rounds`), for the tick's next pass to resume
            state["back_round"] = exc.back_round
            state.pop("exhausted_resume_at", None)
    else:
        state.pop("quota_dry", None)
        state.pop("refusal_retry", None)


def over_lineage(state, run_dir, n_rounds):
    """Refuse a `--rounds` above what the change has left across its runs."""
    cap = lineage_cap(state, run_dir)
    if n_rounds > cap:
        raise config.Error(f"--rounds {n_rounds} is over this change's budget: {cap} of "
                           f"{run_record.policy_of(state)['review_rounds']} rounds across its runs; split or redesign the task")


def failed_at_budget(state):
    """A FAIL that ran out of rounds rather than out of work, so more rounds carry it on.

    Deliberately not part of `needs_recovery`: nothing was interrupted here, so this is no
    recovery decision for the menu to raise, for the seat to be told about or for `announce`
    to swallow the finished-run notice over.  An explicit `--rounds` above the saved budget,
    and no higher than the host's `review_rounds` (`config.policy`), continues it and nothing else
    does -- see `cmd_resume`.
    """
    return (state.get("state") == "fail" and not state.get("review_pr")
            and bool(state.get("worktree")) and Path(state["worktree"]).is_dir()
            and len(state.get("round_summaries") or []) >= (state.get("rounds") or 0) > 0)


def _integration_fail_guards(state, run_dir=None):
    """What every FAIL resumed past the merge shares: it failed there, not in the rounds.

    A run the tick parked `waiting` off such a FAIL shares it too: the branch, base
    and budget still identify the saved work, and the merge note still names why.

    The branch, base and budget identify the saved work, `merge_note` names the delivery
    failure and the log carries it.  Judged or not, rounds left or not, is the caller's
    distinction -- see `integration_note` and `judged_in_integration`.
    """
    if state.get("state") not in ("fail", "waiting") or state.get("review_pr"):
        return False
    if not state.get("worktree") or not Path(state["worktree"]).is_dir():
        return False
    for key in ("branch", "base", "base_sha", "rounds"):
        if not state.get(key):
            return False
    if not state.get("merge_note"):
        return False
    if run_dir is not None:
        try:
            if "not merged:" not in (Path(run_dir) / "log.txt").read_text(errors="replace"):
                return False
        except OSError:
            return False
    return True


def integration_note(state, run_dir=None):
    """A FAIL whose last note came from integration rather than from the rounds.

    The branch is saved with rounds possibly left, but origin moved under it or the rebase
    could not land.  A last round that recorded a judged failure -- a `FAIL` verdict with a
    done-when value and the commit it judged -- is not one of these, however its delivery
    note reads: only the reviewer can clear that tree.  Nor is a last review that failed
    it without being a round -- after a conflict or a final-check fix -- whose older PASS
    of the same commit a resume would otherwise put back.  The old code's synthetic marker
    (`FAIL` with no done-when review and no commit) judged nothing, so it stays eligible.
    Budget is not consulted here: classifying the failure is independent of the budget
    needed to continue it -- see `failed_in_integration` and `cmd_resume`.
    """
    if not _integration_fail_guards(state, run_dir):
        return False
    summaries = state.get("round_summaries") or []
    review = state.get("review") if isinstance(state.get("review"), dict) else {}
    for last in (review, summaries[-1] if summaries else {}):
        if (last.get("verdict") == "FAIL" and last.get("done_when") is not None
                and ("head_sha" in last or "tree_sha" in last)):
            return False
    return True


def failed_in_integration(state, run_dir=None):
    """An integration FAIL with rounds left, so a resume needs no larger `--rounds`.

    Unlike `failed_at_budget` the run continues with the rounds it has left.
    """
    return (integration_note(state, run_dir)
            and len(state.get("round_summaries") or []) < (state.get("rounds") or 0))


def judged_in_integration(state, run_dir=None):
    """A judged FAIL after the rebase with rounds left: a fixer round carries it on.

    Unlike `failed_in_integration` the last round judged the tree -- a `FAIL` verdict with
    a done-when value and the commit it judged -- so the resume spends a fixer round on the
    reviewer's findings, then review, then the merge.  The delivery note still says the last
    word came from integration (`merge_note` set, `not merged:` in the log).  At its budget
    this is a `failed_at_budget` resume with `--rounds`, never this path.
    """
    if not _integration_fail_guards(state, run_dir):
        return False
    summaries = state.get("round_summaries") or []
    if len(summaries) >= (state.get("rounds") or 0):
        return False
    if not summaries:
        return False
    last = summaries[-1]
    return (last.get("verdict") == "FAIL" and last.get("done_when") is not None
            and ("head_sha" in last or "tree_sha" in last))


REBASE_REVIEW_NOTE = re.compile(r"done-when or review after the rebase of \S(?:.*\S)? did not pass")


def _rejected_rebased_review(state, run_dir=None):
    """A recorded blocking FAIL from a separate post-rebase re-review after a passed round,
    with recovery pending, saved budget left, and the reviewed checkout still in place."""
    repo, wt, branch = state.get("repo"), state.get("worktree"), state.get("branch")
    merge_note = state.get("merge_note")
    if (state.get("state") != "fail" or state.get("verdict") != "FAIL"
            or state.get("scratch") or state.get("own_pr") or state.get("merged")
            or state.get("review_pending") or state.get("merge_method") == "merge"
            or run_record.no_review(state) or stands_on_dependency(state)
            or not all(isinstance(v, str) and v for v in (repo, wt, branch, merge_note, state.get("run_id")))
            or not REBASE_REVIEW_NOTE.fullmatch(merge_note)
            or not needs_recovery(state) or not _integration_fail_guards(state, run_dir)):
        return False
    summaries, rounds = state.get("round_summaries"), state.get("rounds")
    if (not isinstance(summaries, list) or not summaries
            or type(rounds) is not int or len(summaries) >= rounds):
        return False
    last = summaries[-1]
    last_head = last.get("head_sha") if isinstance(last, dict) else None
    if not (isinstance(last, dict) and last.get("verdict") == "PASS"
            and last.get("done_when") is True
            and isinstance(last_head, str) and last_head):
        return False
    review = state.get("review")
    head = review.get("head_sha") if isinstance(review, dict) else None
    if not (isinstance(review, dict)
            and type(review.get("returncode")) is int and review["returncode"] == 0
            and review.get("done_when") is True
            and review.get("verdict") == "FAIL"
            and review.get("overridden") is None
            and not review.get("no_review")
            and isinstance(head, str) and head and head != last_head
            and review.get("reviewed_head_sha", head) == head
            and state.get("reviewed_sha") == head):
        return False
    records = state.get("review_records")
    if not (isinstance(records, list)
            and all(isinstance(row, dict) and isinstance(row.get("kind"), str) for row in records)
            and hand_in.Review(records).verdict == "FAIL"):
        return False
    limit = run_record.kept_policy(state).get("review_rounds")
    if not limit or len(summaries) >= limit:
        return False
    if len(summaries) >= lineage_cap(state, run_dir or config.RUNS / state["run_id"]):
        return False
    if wt == repo:
        return False
    try:
        env = gitcall.project_env(wt)
        common = gitcall.common_dir(wt, env)
        if (os.path.samefile(wt, repo)
                or not os.path.samefile(common, gitcall.common_dir(repo, gitcall.project_env(repo)))
                or os.path.samefile(gitcall.git_dir(wt, env=env), common)):
            return False
        return (gitcall.git(wt, "symbolic-ref", "--quiet", "HEAD", env=env) == f"refs/heads/{branch}"
                and gitcall.git(wt, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", env=env) == head)
    except (gitcall.Stopped, config.Error, OSError):
        return False


def restore_pass(state, cfg, identity):
    """Give an integration FAIL back the recorded PASS of exactly the commit and tree it holds,
    so its resume goes on at the merge: its last review's, else a round's under the providers its
    models have now."""
    def passed(row):
        return (isinstance(row, dict) and row.get("verdict") == "PASS" and row.get("done_when") is True
                and all(row.get(key) == identity[key] for key in ("head_sha", "tree_sha")))
    if not passed(state.get("review")):
        if not any(map(passed, state.get("round_summaries") or [])):
            return
        executor, reviewer = state.get("executor"), state.get("reviewer")
        try:
            exec_provider, review_provider = review_providers(cfg, executor, reviewer)
        except config.Error:
            return
        if not exec_provider or not review_provider:
            return
        state["review"] = {"executor": executor, "executor_provider": exec_provider,
                           "reviewer": reviewer, "reviewer_provider": review_provider,
                           "returncode": 0, "verdict": "PASS", "done_when": True,
                           "head_sha": identity["head_sha"], "tree_sha": identity["tree_sha"]}
    state["verdict"] = "PASS"


def resumes_at_merge(state):
    """Whether an integration FAIL's resume spends no review: the PASS it gets back
    (`restore_pass`) is one the resumed run keeps (`invalidate_saved_pass`)."""
    state = {**state, "verdict": None}
    try:
        cfg = config.as_launched(config.load(), state)
        restore_pass(state, cfg, gitcall.commit_identity(state["worktree"]))
    except (config.Error, OSError):
        return False
    return review_pass(state, cfg)


def continue_line(state, run_dir=None):
    """The way on from a FAIL at its round budget, an integration FAIL below it,
    a judged FAIL after the rebase with rounds left, a recorded post-rebase rejection
    pending recovery, a reviewer that never answered, or a run parked `stalled`.  A FAIL whose
    change has no review left has none, unless only its merge is left (`resumes_at_merge`)."""
    if not state.get("run_id") or recorded_rescope(state):
        return ""
    if state.get("state") == "stalled":
        return f"continue: ak run resume {state['run_id']}"
    # Only the no-verdict stop names its resume here: a quota-dry stop inside
    # review leaves the same `review_pending` behind, but its row already says which
    # window it waits for and the tick resumes it by itself.
    if (state.get("state") == "exhausted" and state.get("review_pending")
            and "gave no verdict twice" in (state.get("error") or "")):
        return f"continue: ak run resume {state['run_id']}"
    if failed_at_budget(state):
        # A run can have spent more than its allocation. Other runs can only reduce the limit.
        spent = len(state["round_summaries"])
        limit = run_record.kept_policy(state).get("review_rounds")
        if limit is not None and spent >= limit:
            return ""
        cap = lineage_cap(state, run_dir or config.RUNS / state["run_id"])
        if spent >= cap or rescoped(state):
            return ""
        try:
            rounds = str(cap)
        except ValueError:
            # --rounds takes only decimal digits. If the cap needs hex, offer one more round.
            rounds = str(spent + 1)
        return f"continue: ak run resume {state['run_id']} --rounds {rounds}"
    unjudged = failed_in_integration(state, run_dir)
    if unjudged or judged_in_integration(state, run_dir):
        if (state.get("state") == "fail" and change_spent(state)
                and not (unjudged and resumes_at_merge(state))):
            return ""
        return f"continue: ak run resume {state['run_id']}"
    if _rejected_rebased_review(state, run_dir):
        return f"continue: ak run resume {state['run_id']}"
    return ""


def report_config(cfg=None):
    """Live reports use the run's config; standalone reports tolerate a broken config file.

    Without readable model policy a report cannot establish PASS, but it must still leave
    the original failure and recovery instructions instead of failing while reporting it.
    """
    if cfg is not None:
        return cfg
    try:
        return config.load()
    except config.Error:
        return {"models": {}, "providers": {}}


def delivery(state, cfg=None):
    """The review verdict and the delivery outcome are separate facts.

    `not merged` is a repository run's answer and only a repository run's: a run with no repo
    has no branch to merge, and its workspace is where the work went, so it is `delivered`.
    """
    if state.get("state") == "not_needed":
        return f"not needed: {state['not_needed']}"
    if state.get("state") == "waiting":
        return f"WAITING: {state.get('merge_note') or state.get('error') or 'delivery pending'}"
    # an ending its record decides reads no config: a broken one must not displace what it says
    if state.get("state") in ("error", "fail", "interrupted", "exhausted", "blocked", "waiting_login",
                              "stopped") or not review_pass(state, report_config(cfg), ended=True):
        return "FAIL"
    if state.get("scratch"):
        return "PASS, delivered"
    if state.get("merged"):
        return "PASS, merged"
    reason = state.get("merge_note")
    if not reason:
        reason = ("review only" if state.get("review_pr") else
                  "--no-merge" if state.get("no_merge") else "delivery did not finish")
    return f"PASS, not merged: {reason}"


def run_for_pr(url):
    """(run_dir, state) of the run that opened that PR, or (None, None)."""
    for run_dir in run_record.run_dirs():
        state = run_record.read_state(run_dir)
        if state and state.get("pr") == url:
            return run_dir, state
    return None, None


def first_queued(state):
    """When this run entered the slot queue; older records kept only their start."""
    return _first_time(state.get("queued_at"), state.get("started_at"))


def slot_started(state):
    """When this run took its slot."""
    return _first_time(state.get("slot_started_at"))


def _first_time(*times):
    """The first of those times that is a finite positive number, else 0: any other is no record
    of the moment, and one such would stop every seat's sort."""
    return next((at for at in times if run_record.finite_number(at) and at > 0), 0)


def seat_runs(name):
    """Every run that seat launched which stopping it stops (`stop.stop_owned_runs`), each one
    `ak run stop` takes: one not ended, an `error` still waiting on its owner or on the tick's
    retry."""
    found = []
    try:
        # an ended run is known by its compact record: parsing 8,500 of them was over half the
        # time an ordinary seat's move took (23 Dec 2026)
        for run_dir, state in run_record.matching(
                lambda held: held.get("state") == "error" or held.get("state") not in run_record.ENDED):
            try:
                if launched_session(state) == name and (
                        state.get("state") != "error" or unfinished(state) or going(state)):
                    found.append(run_dir)
            except (OSError, ValueError, config.Error):
                continue
    except OSError:
        pass        # no listing, no run
    return found


def launched_name(state):
    """The name of the seat this run was launched from as it recorded it, or None: from none.

    `session` is what a run.json written before the field was renamed calls the same thing.
    """
    name = state.get("launched_session") or state.get("session")
    return name if isinstance(name, str) and name else None


def launched_session(state, resolved=None):
    """The seat this run was launched from, by its name now (`launched_name`), or None.

    A pass over many runs hands each call the same `resolved`, so a seat many runs name is
    resolved once: following a rename reads the seat's record.
    """
    name = launched_name(state)
    if name is None:
        return None
    if resolved is None:
        return config.resolve_session(name)
    if name not in resolved:
        resolved[name] = config.resolve_session(name)
    return resolved[name]


def launched_first(state):
    """Whether the seat this run was launched from is marked first (`config.seat_first`): name and
    mark in one walk, so a rename meanwhile cannot split the two, and not where neither reads."""
    try:
        return config.seat_first(config.followed_session(launched_name(state))[1])
    except config.Error:
        return False


def launched_at(state):
    """When this run was launched, its earliest recorded `queued_at` or `started_at`, or None:
    the loop restamps a queued run's `started_at` as it starts, and a recovery its `queued_at`,
    so an old run can start after a seat that took its seat's name was made."""
    stamps = [stamp for key in ("started_at", "queued_at")
              if isinstance(stamp := state.get(key), (int, float)) and not isinstance(stamp, bool)]
    return min(stamps, default=None)


def run_session(state):
    """`launched_session(state)`, falling back to its recorded name (`launched_name`) when the
    live seat file cannot be read: a post-launch edit never aborts a run's own bookkeeping."""
    try:
        return launched_session(state)
    except config.Error:
        return launched_name(state)


def runs_by_seat(records):
    """Each seat's runs, (run_dir, state) as `records` has them, under the name it goes by now:
    every seat a run names resolved once (`launched_session`), and runs launched from none, or
    from a name whose renames will not resolve, left out."""
    resolved, mine = {}, {}
    for run_dir, state in records:
        try:
            seat = launched_session(state, resolved)
        except config.Error:
            seat = resolved[launched_name(state)] = None
        if seat is not None:
            mine.setdefault(seat, []).append((run_dir, state))
    return mine


def needs_recovery(state):
    """Work a resume could still carry on.  `blocked` and a rescoped `fail` (`rescoped`) never
    are: the task itself is what changes.

    A resume leaves `recovery_pending` on the record it starts from, so an attempt that ends
    `blocked` or rescoped would otherwise be offered for recovery it is refused -- see
    `cmd_resume`.  A `stopped` run is a deliberate end, never an accident to offer back. Line
    members belong to the lander even if an earlier attempt left a recovery mark.
    """
    return (not landing_line(state) and not rescoped(state) and
            state.get("state") not in (*run_record.ACTIVE, "pass", "blocked", "stopped", "not_needed") and
            (state.get("state") in ("interrupted", "exhausted", "stalled", "waiting_login") or
             bool(state.get("recovery_pending"))))


def recovery_reason(state):
    return ((state.get("error") if state.get("state") in ("error", "exhausted", "stalled",
                                                          "waiting_login") else None) or
            ("Resume attempt failed; `ak run status` shows the failed checks or review."
             if state.get("state") == "fail" and state.get("recovery_pending") else None) or
            state.get("interruption_reason") or
            state.get("error") or "The run stopped before recording completion.")


def interrupt(state, reason):
    state.update(state="interrupted", interrupted_at=time.time(),
                 interruption_reason=reason, recovery_pending=True)
    # finished_at and the review verdict describe completion, never detection of a dead loop.
    return state


def loop_death(state):
    """The last entry of `deaths` where it is the ending of the loop the record names now, else None.

    An entry speaks of the loop that was running when it was noted, and a resume starts a new
    loop and leaves `deaths` as it was: an entry noted before the record's loop started
    (`process_identity`) is an earlier loop's, whatever pid it names, for a pid comes round
    again, after a reboot above all.  The pid still has to match: a resume reaps the loop it
    answers and then records its own process as the next loop, so that death is noted after
    the next loop's start.  The start counts from the boot time, which /proc gives in whole
    seconds, so it can read up to a second before the loop really started; an entry noted in
    that second is this loop's, since its own death can be noted that soon, while an earlier
    loop's would need its pid handed out again within the second.  A record that names no
    start, or an entry no time, is read by its pid alone.
    """
    deaths = state.get("deaths")
    death = deaths[-1] if isinstance(deaths, list) and deaths else None
    if not isinstance(death, dict) or death.get("pid") != state.get("pid"):
        return None
    identity = state.get("process_identity")
    start = identity.get("started_at") if isinstance(identity, dict) else None
    at = death.get("at")
    if all(isinstance(t, (int, float)) and not isinstance(t, bool) for t in (at, start)) and at < start:
        return None
    return death


def restart_ended(state):
    """Whether a restart of the host, not a death of its own, ended the loop the record names
    now: it was started under another boot (`process_identity`), so a restart came between its
    start and its ending, however many and however close.  Its entry in `deaths` says so
    (`restart`), and no such ending counts towards the third death in an hour that parks a run
    or the ten minutes after a resume.  Once: an ending the tick has resumed (`resumed_at`) and
    is asked about again is of a resume that never took the record over, a death like any
    other, so a run that cannot be resumed is parked in the end.
    """
    ending = loop_death(state)
    if ending is not None:
        return bool(ending.get("restart")) and not ending.get("resumed_at")
    identity = state.get("process_identity")
    boot = identity.get("boot") if isinstance(identity, dict) else None
    now = host.boot_id()
    return bool(boot and now) and boot != now


def dead_parked(state):
    """Whether the tick parked the loop the record names now, at its third death in an hour: a
    park an earlier loop's death carries ended when a resume started the next loop."""
    return bool((loop_death(state) or {}).get("parked"))


def tick_resumes(state):
    """A dead loop the tick continues itself, so its death is nobody's news.

    The dead-loop pass resumes a run whose loop process is gone in the tick that notices
    it, and puts the record straight back: an interruption `ak run status` reaped in between
    is one about to be undone, and spending the run's one recovery card on it would tell
    the seat about a death nobody had to answer.  A death the pass has given up on -- the
    third within an hour, which it parks itself -- and a launch that never got as far as a
    worktree are what is left for a person.
    """
    if dead_parked(state):
        return False
    # Exactly what the pass itself will carry on, so the two never disagree over one
    # record: without a workspace to go back to there is nothing to continue, and a
    # recorded worktree that has gone is the one it hands back to a person.
    wt = state.get("worktree")
    return bool(wt) and Path(wt).is_dir()


def _supersession_branch(state, key):
    # Two receipts can both omit the repo. A malformed repo must not match an omitted one.
    repo = state.get("repo")
    if repo is None or isinstance(repo, str):
        return repo, run_record.text(state, key)
    return None, None


def supersession_index(states):
    """Newest-first replacements per title and per branch: build once, then test runs
    without rescanning.

    `states` is an iterable of states, or `(run_dir, state)` pairs as `run_records`
    yields. Answers `{title: [(finished_when, run_id, display, repo)]}` for merged runs
    with a title, and `{("from", repo, branch): [...]}` for every run relaunched
    `from:` a branch, each with a numeric finish (or start), newest first. Read-only.
    A merged relaunch is also answered under `{("merged-from", repo, branch): [...]}`,
    for the settled question, which only a merged replacement ends.
    """
    index = {}
    for item in states:
        other = item[1] if isinstance(item, (tuple, list)) and len(item) == 2 else item
        if not isinstance(other, dict):
            continue
        when = other.get("finished_at") or other.get("started_at") or 0
        if not isinstance(when, (int, float)) or isinstance(when, bool):
            continue
        title = run_record.text(other, "title")
        if other.get("merged") and title:
            index.setdefault(title, []).append(
                (when, other.get("run_id"), other.get("run_id") or title, run_record.text(other, "repo")))
        repo, branch = _supersession_branch(other, "from")
        if branch:
            entry = (when, other.get("run_id"), other.get("run_id") or branch)
            index.setdefault(("from", repo, branch), []).append(entry)
            if other.get("merged"):
                index.setdefault(("merged-from", repo, branch), []).append(entry)
    for entries in index.values():
        entries.sort(key=lambda entry: entry[0], reverse=True)
    return index


def _elsewhere(repo, other):
    """Whether two runs are of two projects by the repository each records; one that names none may be of any."""
    return None not in (repo, other) and repo != other


def seat_candidates(name, records):
    """Those of `records`, in their order, that can decide for that seat: its own runs, and every
    run of one's title or launched `from:` one's branch.  Which of these replaced one is
    `superseded_by`'s to say, so a repository, an ending or a time leaves none out here."""
    mine = runs_by_seat(records).get(name, [])
    own = {run_dir for run_dir, _ in mine}
    titles, branches = ({run_record.text(state, key) for _, state in mine} - {None}
                        for key in ("title", "branch"))
    return [(run_dir, state) for run_dir, state in records
            if run_dir in own or run_record.text(state, "title") in titles
            or run_record.text(state, "from") in branches]


def superseded_by(state, records=None, index=None, merged_only=False):
    """The later run that replaced this one, or None. Read-only.

    A `↳` row appears only for a run nobody has replaced: a later merged run of the
    same title and project supersedes it, and so does a later run relaunched `from:` its branch in
    its repository, whatever that run's own ending -- the orchestrator took the work up
    again, and its title often says `(continued from its branch)`.  `r` names the
    replacement as `superseded by <run id>`.
    A merged run never supersedes itself. `records` is an iterable of states already
    read; when omitted the runs on disk are read once, never written. `index` is a
    `supersession_index` over the same states: pass it when testing many runs, so one
    draw scans the records once instead of once per run per seat. With `merged_only`
    only a replacement that merged counts: a relaunch still running settles nothing.
    """
    title, project = run_record.text(state, "title"), run_record.text(state, "repo")
    repo, branch = _supersession_branch(state, "branch")
    if not (title or branch) or state.get("merged"):
        return None
    mine = state.get("finished_at") or state.get("started_at") or 0
    if not isinstance(mine, (int, float)) or isinstance(mine, bool):
        mine = 0
    if index is not None:
        relaunched = ("merged-from" if merged_only else "from", repo, branch)
        titled = [entry[:3] for entry in index.get(title, ()) if not _elsewhere(project, entry[3])]
        later = [(when, display) for when, run_id, display in (*titled, *index.get(relaunched, ()))
                 if run_id != state.get("run_id") and when > mine]
        return max(later)[1] if later else None
    found = []
    if records is None:
        from . import menu  # here, not at the top: the menu draws without the loop
        for run_dir in run_record.run_dirs():
            other = run_record.read_state(run_dir)
            if other and not menu.smoke_run(other):
                found.append(other)
    else:
        for item in records:
            other = item[1] if isinstance(item, (tuple, list)) and len(item) == 2 else item
            if isinstance(other, dict):
                found.append(other)
    best, newest = None, mine
    for other in found:
        if merged_only and not other.get("merged"):
            continue
        if not ((title and other.get("merged") and other.get("title") == title
                 and not _elsewhere(project, run_record.text(other, "repo"))) or
                (branch and other.get("from") == branch and other.get("repo") == repo)):
            continue
        if other.get("run_id") == state.get("run_id"):
            continue
        when = other.get("finished_at") or other.get("started_at") or 0
        if not isinstance(when, (int, float)) or isinstance(when, bool):
            continue
        if when > newest:
            best, newest = other, when
    return (best.get("run_id") or best.get("title")) if best else None


def is_superseded(state, records=None, index=None, merged_only=False):
    """Whether a later run replaced this one (see `superseded_by`). Read-only."""
    return superseded_by(state, records, index, merged_only) is not None


def settled(state, index=None):
    """Whether an ending is already its orchestrator's: handed back to the seat that launched
    it or waiting for that seat's next quiet prompt, acknowledged, or superseded by later work.

    These are the endings `menu.v5o_needs_look` counts as nobody's question, and as there
    an `exhausted` run the tick cannot resume is no ending: neither a hand-back nor its
    age settles it, only an acknowledgement -- or a later merged run taking the work up,
    which ends the question however the run parked.  `index` is a `supersession_index`;
    without one supersession is not read.
    """
    if state.get("state") == "exhausted":
        return bool(state.get("recovery_acknowledged_at")
                    or (index is not None
                        and is_superseded(state, None, index, merged_only=True)))
    return bool(state.get("handed_back") or state.get("handback_pending")
                or state.get("recovery_acknowledged_at")
                or (index is not None and is_superseded(state, None, index)))


def mark_looked_at(run_dir):
    """Opening a run by number, `ak run status <id>` or `2 acknowledge` marks it looked at.

    Sets `recovery_acknowledged_at` for `fail`, `error` and `pass` as well, so an
    ending under a live seat counts as `needs a look` until it is looked at, then as
    merged-or-gone, never `needs a look` again. A scheduled error is still working,
    like a merge wait: inspecting it does not cancel its retry; `ak run stop` does.
    A PASS still waiting on its merge leaves the menu the same way: looked at is
    looked at. Returns True when it marked.  Through `record`, so a notice's told mark
    written meanwhile stays.
    """
    try:
        with run_record.record(run_dir) as current:
            if (not current or current.get("state") not in run_record.ENDED
                    or current.get("state") == "error" and going(current)
                    or current.get("recovery_acknowledged_at")):
                return False
            current["recovery_acknowledged_at"] = time.time()
            drop_error_retry(current)
    except run_record.Unreadable:
        return False
    return True


def acknowledge(run_dir):
    try:
        with run_record.record(run_dir) as state:
            waiting = state and (needs_recovery(state) or state.get("state") in run_record.FAILED)
            if not waiting or state.get("recovery_acknowledged_at"):
                raise config.Error("the run is no longer waiting for recovery")
            state["recovery_acknowledged_at"] = time.time()
            drop_error_retry(state)
    except run_record.Unreadable:
        raise config.Error("the run is no longer waiting for recovery") from None


ERROR_RETRY_CAP = 3600  # an errored run is retried at most hourly, however long the ladder


def error_retry_delay(retries):
    """How long the tick waits before retry number `retries` of an errored run.

    The loop's own transient ladder first -- the 1, 5, 15, 30 and 60 minutes a
    worker turn waits between attempts -- then hourly, indefinitely.  A provider
    that died under the run is worth another hour's patience every hour; giving
    up is the owner's decision, and he makes it with `ak run stop`.
    """
    if retries < len(turns.TRANSIENT_BACKOFF):
        return turns.TRANSIENT_BACKOFF[retries]
    return ERROR_RETRY_CAP


def drop_error_retry(state, *, episode=False):
    """Remove the tick's retry stamps; `episode` also forgets when the error began."""
    state.pop("error_retry_at", None)
    state.pop("error_retries", None)
    if episode:
        state.pop("error_since", None)


def schedule_error_retry(state, now=None):
    """Stamp the tick's next retry of this errored run onto its record.

    `error_retries` is the rung already tried, kept across attempts so the ladder
    never restarts: a run that errors again an hour later waits another hour, not
    another minute.  `error_since` is the error at the foot of that ladder, which
    `tick_admission` counts the day from, kept across attempts too.  Only the
    stamps are written here; whether the run can be resumed at all is
    `error_resumable`'s answer, taken before this is called.
    """
    now = time.time() if now is None else now
    since = state.get("error_since")
    if not isinstance(since, (int, float)) or isinstance(since, bool):
        ended = state.get("finished_at")
        state["error_since"] = (ended if isinstance(ended, (int, float))
                                and not isinstance(ended, bool) else now)
    retries = state.get("error_retries") or 0
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        retries = 0
    state["error_retries"] = retries
    state["error_retry_at"] = now + error_retry_delay(retries)
    return state


def error_resumable(state, run_dir):
    """Whether an errored run is one a resume could carry on.

    The same checks `resume_run` refuses on, asked before anything is scheduled:
    a worktree that is still there, the keys a resume replays, and -- for a task
    run -- a task that still parses with a done-when.  A job's run is its job's to
    settle, never the tick's.  A run that fails any of the others is parked for a
    person, not for the tick: retrying a task nobody can run would only fail on
    the hour, every hour, saying nothing new.
    """
    if state.get("review_pr"):
        return False  # the watch relaunches the review itself; the run is never resumed
    if state.get("job_id"):
        return False  # its job settles it or reruns it elsewhere; a retry would race that
    wt = state.get("worktree")
    if not wt or not Path(wt).is_dir():
        return False
    keys = (("worktree", "rounds") if state.get("scratch") else
            ("repo", "worktree", "branch", "base", "base_sha", "rounds"))
    if any(not state.get(key) for key in keys):
        return False
    try:
        _, body, _ = taskfile.parse_task(Path(run_dir) / "task.md")
        taskfile.done_when(body, Path(run_dir) / "task.md")
    except (OSError, config.Error):
        return False
    return True


def park_error(run_dir, state, now=None):
    """Schedule the tick's retry for a run that just ended in error, or park it.

    An admitted, resumable error is born scheduled: the status line says when,
    and the seat stays working. Anything else -- a by-hand run, a settled ending,
    a worktree already gone, a task that never parsed -- keeps no stamp, so the
    run reads parked for a person from the start. Stale stamps from an earlier
    episode come off with it: the rung goes with the hour, and a run that is
    resumable again starts a new ladder.
    """
    if tick_admission(state, now=now) and error_resumable(state, run_dir):
        schedule_error_retry(state, now=now)
    else:
        drop_error_retry(state)
    return state


def exhausted_wait(state):
    """What the tick brings back to an `exhausted` run: `window`, `reviewer`, or nothing.

    A quota run waits on a provider window; a run off a dead reviewer -- which carries
    no quota mark, because no window was ever spent -- waits on a reviewer being
    eligible again.  `watch.resume_exhausted` resumes those two by itself and no other:
    rounds spent, a stopped tool or a reviewer stuck without a verdict wait on nobody
    until `ak run resume`, so `going` reads this too, and a run nothing will move keeps
    no seat working.  A run a later merged run replaced waits on neither: the tick
    stands down, marked `replaced`, and the wait is over however the run parked.
    """
    if state.get("state") != "exhausted":
        return ""
    if state.get("replaced"):
        return ""
    if state.get("quota_dry"):
        return "window"
    if reviewer_transport_dead(state.get("error")):
        return "reviewer"
    return ""


def may_be_going(state):
    """An error needs a retry time. Only the whole record can tell if it is still admitted."""
    word = state.get("state")
    if word == "error":
        at = state.get("error_retry_at")
        return isinstance(at, (int, float)) and not isinstance(at, bool)
    return word in run_record.GOING


def going(state, now=None):
    """Whether the run keeps its seat working while it lasts.

    The `record.GOING` states -- queued, running, waiting, exhausted, stalled,
    waiting_login -- which resume themselves or are already running, plus an
    error the tick will retry. Errors and waits on a target ref need current admission:
    an old stamp cannot keep a seat working after its retry stopped being allowed,
    and an exhausted run keeps one working only while the tick, or its job, can resume it
    (`exhausted_wait`): one that waits on nobody is his, not going. Line members
    stay going until the lander ends them.
    """
    if not may_be_going(state):
        return False
    if landing_line(state):
        return True  # the line is unfinished work, not an ending with timed recovery
    if state.get("state") in ("error", "waiting") and not tick_admission(state, now=now):
        return False
    if state.get("state") == "exhausted":
        return bool(exhausted_wait(state))
    return True


def conflict_upstream(state):
    """The `origin/<base>` a rebase conflict was against, from the loop's own words.

    The conflict notes name it -- `the rebase of origin/main conflicted` -- so
    the tick waits on exactly what the loop tripped over.  A note that names
    nothing waits on the run's base, which is what integration rebases onto.
    The capture stops at a `;`: the fixer note ends `... of origin/main; it was
    aborted`, and `origin/main;` is a ref that can never move.
    """
    match = re.search(r"(?:rebase|merge) of ([^\s;]+)", state.get("merge_note") or "")
    if match:
        return match.group(1)
    return f"origin/{state.get('base') or 'main'}"


CONFLICT_NOTE = re.compile(r"conflict|did not finish the (?:rebase|merge)", re.I)


def tick_admission(state, now=None):
    """Why the tick may take up this ending, or nothing if it belongs to a person.

    Line members belong to the lander until they end, however long they wait.
    A telling or acknowledgement settles an ending for good. Only an untold
    ending under a day old, from a session that still exists, is the tick's.
    Following the launch name also keeps a renamed seat's runs with that seat.
    """
    if landing_line(state):
        return "in line to land"
    if any(state.get(key) for key in (
            "handed_back", "recovery_notified", "recovery_acknowledged_at")):
        return ""
    now = time.time() if now is None else now
    ended = state.get("finished_at")
    if not run_record.finite_number(ended):
        return ""
    since = state.get("error_since") if state.get("state") == "error" else None
    if run_record.finite_number(since):
        ended = since
    if not 0 <= now - ended < 86400:
        return ""
    try:
        seat = launched_session(state)
        if not seat or not config.session_path(seat).is_file():
            return ""
    except config.Error:
        return ""
    return (f"session {seat} exists; ending under 24h old; "
            "not handed back, carded or acknowledged")


def parkable_conflict(state, run_dir=None, now=None):
    """Whether this FAIL waits on main rather than on a person.

    A rebase or merge the loop could not land -- conflicted, or a fixer that did
    not finish it -- with rounds still to spend and the saved branch behind it.
    The work is reviewed; only main stands in its way, and main keeps moving.  A
    conflict FAIL at its budget is not one of these: more rounds are the owner's
    decision, never the tick's. Only an untold, unacknowledged ending under a
    day old from a session that still exists may be parked: anything the seat
    moved past is history, and a by-hand run waits for a person.  A job's run is
    never parked: its job has already settled that FAIL, and alone decides what next.
    """
    if state.get("job_id"):
        return False
    if not CONFLICT_NOTE.search(state.get("merge_note") or ""):
        return False  # cheap first: most FAILs never reach the log read below
    if len(state.get("round_summaries") or []) >= (state.get("rounds") or 0):
        return False
    if not tick_admission(state, now=now):
        return False
    return _integration_fail_guards(state, run_dir)


_SYMREF_MAXDEPTH = 5    # matches Git's SYMREF_MAXDEPTH in refs.h
_SYMLINK_MAX = 40       # POSIX SYMLOOP_MAX / Linux MAXSYMLINKS bound


def _ref_base(own, common, ref):
    """Map a Git ref name to `(store_dir, relative_ref)`, failing on unsafe paths."""
    if (not ref or any(ch in ref for ch in "\0\r\n")
            or ref.startswith("/") or ref.endswith("/") or "//" in ref
            or any(part in ("", ".", "..") for part in ref.split("/"))):
        raise config.Error("invalid Git ref name")
    store, rel = own, ref
    if ref.startswith("main-worktree/"):
        store, rel = common, ref.removeprefix("main-worktree/")
    elif ref.startswith("worktrees/"):
        parts = ref.split("/", 2)
        if len(parts) != 3:
            raise config.Error("invalid Git ref name")
        store, rel = common / "worktrees" / parts[1], parts[2]
    if "/" not in rel or rel.startswith(("refs/bisect/", "refs/worktree/", "refs/rewritten/")):
        return store, rel
    if rel.startswith("refs/"):
        return common, rel
    raise config.Error("invalid Git ref name")


def _path_pointer(path, *, optional=False):
    """Identity of a Git layout pointer without watching a Git directory's ctime."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if optional:
            return None
        raise
    # A directory's ctime moves on index.lock from a background status.
    return ("dir", info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else ("entry", gitcall._stat_id(info))


def _symbolic_ref(wt, env, ref, *, recurse=True):
    """Resolve `ref` as a symbolic ref, None if direct/unborn, raising on corrupt or stopped Git."""
    cmd = ["git", "-C", str(wt), "symbolic-ref", "--quiet",
           *([] if recurse else ["--no-recurse"]), "--", ref]
    code, out, err = gitcall.tool_run(cmd, env=env, decode=bytes)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(f"git symbolic-ref stopped in {wt}")
    if code == 1 and not out:
        return None
    if code == 0 and out.endswith(b"\n") and len(out) > 1:
        return os.fsdecode(out.removesuffix(b"\n"))
    raise config.Error(f"cannot read symbolic ref in {wt}")


def _resolve_dir(path, root_dir):
    """Resolve `path`, recording every symlink hop and each dir stat at or under `root_dir`."""
    root_parts = Path(os.path.abspath(root_dir)).parts
    rel_parts = path.relative_to(root_dir).parts
    cur = Path(root_parts[0])
    pending = ([(p, False) for p in root_parts[1:-1]]
               + [(root_parts[-1], True)]
               + [(p, True) for p in rel_parts])
    hops, dirs, count = [], [], 0
    while pending:
        part, watch = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        nxt = cur / part
        linfo = os.lstat(nxt)
        if stat.S_ISLNK(linfo.st_mode):
            count += 1
            if count > _SYMLINK_MAX:
                raise config.Error("symlink chain too deep in Git refs")
            raw = os.readlink(os.fsencode(nxt))
            hops.append((nxt, gitcall._stat_id(linfo), raw))
            target = Path(os.fsdecode(raw))
            tparts = target.parts[1:] if target.is_absolute() else target.parts
            if target.is_absolute():
                cur = Path(target.parts[0])
            if tparts:
                # Watch the resolved target dir itself, never /tmp or .git parents above it.
                pending = [(p, False) for p in tparts[:-1]] + [(tparts[-1], watch)] + pending
            continue
        if not stat.S_ISDIR(linfo.st_mode):
            raise config.Error("unexpected non-directory in Git refs")
        cur = nxt
        if watch:
            dirs.append((cur, gitcall._stat_id(linfo)))
    info = os.lstat(cur)
    if not stat.S_ISDIR(info.st_mode):
        raise config.Error("unexpected non-directory in Git refs")
    return tuple(hops), tuple(dirs), (cur, gitcall._stat_id(info))


def _absent_ref_parent(path, refs_root):
    """Nearest existing directory under `refs_root`, so a transient loose symref still trips."""
    cur = path.parent
    while True:
        try:
            os.lstat(cur)
        except FileNotFoundError:
            if cur in (refs_root, cur.parent):
                return None
            cur = cur.parent
            continue
        return _resolve_dir(cur, refs_root)


def _read_regular_ref(path, linfo=None):
    """Read a regular ref file without following symlinks or blocking on a FIFO."""
    linfo = os.lstat(path) if linfo is None else linfo
    if not stat.S_ISREG(linfo.st_mode):
        raise config.Error("unsupported Git ref entry")
    with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as fh:
        finfo = os.fstat(fh.fileno())
        if not stat.S_ISREG(finfo.st_mode) or (linfo.st_dev, linfo.st_ino) != (finfo.st_dev, finfo.st_ino):
            raise config.Error("Git ref changed while reading")
        data = fh.read(gitcall.METADATA_CAP + 1)
        if len(data) > gitcall.METADATA_CAP:
            raise config.Error("Git ref exceeds size bound")
        return gitcall._stat_id(linfo), gitcall._stat_id(finfo, fh.fileno()), data


def _files_head_chain(own, common):
    """Bounded identity snapshot of `HEAD` and its symbolic ref chain in a files backend."""
    ref, seen, chain = "HEAD", set(), []
    for _ in range(_SYMREF_MAXDEPTH):
        if ref in seen:
            raise config.Error("HEAD symbolic ref chain is cyclic")
        seen.add(ref)
        store, rel = _ref_base(own, common, ref)
        path = store / rel
        try:
            linfo = os.lstat(path)
            links = _resolve_dir(path.parent, store / "refs") if rel.startswith("refs/") else ()
            if stat.S_ISLNK(linfo.st_mode):
                # After pack-refs a symlink HEAD has no loose target: use the link's own identity.
                target = os.readlink(os.fsencode(path))
                if not target.startswith(b"refs/"):
                    raise config.Error("unsupported symbolic ref link")
                chain.append((ref, "link", links, gitcall._stat_id(linfo), target))
                ref = os.fsdecode(target)
                continue
            entry = _read_regular_ref(path, linfo)
        except FileNotFoundError:
            if not rel.startswith("refs/"):
                raise config.Error("missing Git HEAD")
            return ref, (*chain, (ref, "absent", _absent_ref_parent(path, store / "refs")))
        chain.append((ref, "file", links, *entry))
        if not entry[2].startswith(b"ref:"):
            return (None if len(chain) == 1 else ref), tuple(chain)
        target = entry[2][4:].lstrip(b" \t").rstrip(b" \t\r\n")
        if not target or any(b in target for b in (b"\n", b"\r", b"\0")):
            raise config.Error("malformed symbolic ref")
        ref = os.fsdecode(target)
    raise config.Error("HEAD symbolic ref chain is too deep")


def _reftable_table_id(reftable, name):
    """Identity of one table file named in `reftable/tables.list`."""
    if b"/" in name or b"\0" in name or name in (b".", b".."):
        raise config.Error("invalid reftable entry")
    fid = _config_file_id(reftable / os.fsdecode(name))
    if not (isinstance(fid[1], tuple) and fid[1][0] == "file"):
        raise config.Error("unsupported reftable entry")
    with open(fid[1][1], "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as fh:
        finfo = os.fstat(fh.fileno())
        if not stat.S_ISREG(finfo.st_mode) or gitcall._stat_id(finfo) != fid[1][2]:
            raise config.Error("reftable entry changed while reading")
        digest = hashlib.file_digest(fh, "sha256").digest()
        after = os.fstat(fh.fileno())
        if (fh.tell() != finfo.st_size
                or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                    finfo.st_size, finfo.st_mtime_ns, finfo.st_ctime_ns
                )):
            raise config.Error("reftable entry changed while reading")
    return name, fid, finfo.st_size, finfo.st_mtime_ns, digest


def _reftable_tables(stores):
    """Bounded identity snapshot of each reftable stack's directory, `tables.list`, and tables."""
    out = []
    for s in stores:
        reftable = s / "reftable"
        try:
            dir_id = _resolve_dir(reftable, reftable)
            list_ref = _read_regular_ref(reftable / "tables.list")
            entries = tuple(_reftable_table_id(reftable, name)
                            for name in list_ref[2].splitlines() if name)
        except OSError:
            raise config.Error("cannot read reftable") from None
        out.append((s, dir_id, list_ref, entries))
    return tuple(out)


def _reftable_head_state(wt, env, own, common):
    """Bounded snapshot of the reftable stacks and HEAD chain that feed `onbranch`."""
    ref, seen, chain, stores = "HEAD", set(), [], {own}
    for _ in range(_SYMREF_MAXDEPTH):
        if ref in seen:
            raise config.Error("HEAD symbolic ref chain is cyclic")
        seen.add(ref)
        stores.add(_ref_base(own, common, ref)[0])
        target = _symbolic_ref(wt, env, ref, recurse=False)
        if target is None:
            terminal = None if not chain else ref
            chain.append((ref, None))
            break
        chain.append((ref, target))
        ref = target
    else:
        raise config.Error("HEAD symbolic ref chain is too deep")
    return terminal, (_path_pointer(own / "HEAD"), tuple(chain), _reftable_tables(sorted(stores)))


def _onbranch_changed(wt, onbranch):
    """Whether any filesystem input sampled by `_onbranch_inputs` changed."""
    own, common, fmt, resolved, dot_ptr, common_ptr, head = onbranch
    try:
        if (_path_pointer(Path(wt) / ".git") != dot_ptr
                or _path_pointer(own / "commondir", optional=True) != common_ptr):
            return True
        if fmt == "files":
            return _files_head_chain(own, common) != (resolved, head)
        head_ptr, _, tables = head
        return (_path_pointer(own / "HEAD") != head_ptr
                or _reftable_tables(entry[0] for entry in tables) != tables)
    except (OSError, config.Error):
        return True


def _onbranch_inputs(wt, env):
    """Snapshot the ref inputs Git reads for `includeIf.onbranch:`."""
    try:
        own, common = gitcall.git_dir(wt, env=env), gitcall.common_dir(wt, env=env)
    except gitcall.Stopped:
        raise gitcall.Stopped(f"git rev-parse stopped in {wt}") from None
    except config.Error:
        raise config.Error(f"cannot read Git directory in {wt}") from None
    code, out, err = gitcall.tool_run(["git", "-C", str(wt), "rev-parse", "--show-ref-format"], env=env)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(f"git rev-parse stopped in {wt}")
    if code != 0:
        raise config.Error(f"cannot read ref storage in {wt}")
    fmt = out.strip()
    if fmt == "--show-ref-format":
        if (own / "reftable").exists() or (common / "reftable").exists():
            raise config.Error(f"unsupported ref storage in {wt}")
        fmt = "files"
    elif fmt not in ("files", "reftable"):
        raise config.Error(f"unsupported ref storage in {wt}")
    # Verify Git itself resolves HEAD cleanly so corrupt or truncated loose refs fail safely.
    resolved = _symbolic_ref(wt, env, "HEAD")
    terminal, head = (_files_head_chain(own, common) if fmt == "files"
                      else _reftable_head_state(wt, env, own, common))
    if terminal != resolved:
        raise config.Error(f"HEAD changed while reading in {wt}")
    return (own, common, fmt, resolved, _path_pointer(Path(wt) / ".git"),
            _path_pointer(own / "commondir", optional=True), head)


def _origin_git(wt, env, *args):
    # Git config errors can quote included paths or values; drop raw stderr.
    try:
        return gitcall.git(wt, *args, env=env, decode=bytes)
    except gitcall.Stopped:
        raise gitcall.Stopped(f"git {args[0]} stopped in {wt}") from None
    except config.Error:
        raise config.Error(f"cannot read origin config in {wt}") from None


def _config_file_id(path, *, optional=False):
    """Identity of a config file and every symlink hop to it, never a dir's ctime."""
    parts = Path(path).absolute().parts
    cur, pending = Path(parts[0]), list(parts[1:])
    hops, count, info = [], 0, None
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            cur, info = cur.parent, None
            continue
        nxt = cur / part
        try:
            linfo = os.lstat(nxt)
            raw = os.readlink(os.fsencode(nxt)) if stat.S_ISLNK(linfo.st_mode) else None
        except OSError as exc:
            if optional:
                return tuple(hops), ("err", nxt, exc.errno)
            raise
        if raw is not None:
            count += 1
            if count > _SYMLINK_MAX:
                if optional:
                    return tuple(hops), "loop"
                raise config.Error("symlink chain too deep in Git config")
            hops.append((nxt, gitcall._stat_id(linfo), raw))
            target = Path(os.fsdecode(raw))
            if target.is_absolute():
                cur, info = Path(target.parts[0]), None
                pending = list(target.parts[1:]) + pending
            else:
                pending = list(target.parts) + pending
            continue
        if pending and not stat.S_ISDIR(linfo.st_mode):
            if optional:
                return tuple(hops), None
            raise config.Error("non-directory component in Git config path")
        cur, info = nxt, linfo
    info = os.lstat(cur) if info is None else info
    if stat.S_ISDIR(info.st_mode):
        return tuple(hops), ("dir", cur, info.st_dev, info.st_ino)
    return tuple(hops), ("file", cur, gitcall._stat_id(info))


def _include_path(source, base, entry, get_prefix):
    """Filesystem path named by an `include.path` or `includeIf.*.path` entry, or None."""
    key, sep, raw = entry.partition(b"\n")
    if not sep or not raw or not (
        key == b"include.path" or (key.startswith(b"includeif.") and key.endswith(b".path"))
    ):
        return None
    named = os.fsdecode(raw)
    if named.startswith("%(prefix)/"):
        inc = Path(get_prefix() + named.removeprefix("%(prefix)/"))
    elif named.startswith("~"):
        try:
            inc = Path(named).expanduser()
        except RuntimeError:
            return None
    else:
        inc = Path(named)
    if inc.is_absolute():
        return inc
    if source.startswith(b"file:"):
        return (base / os.fsdecode(source.removeprefix(b"file:"))).parent / inc
    return None


def _read_git_pointer(base, path, file_id, wt, prefix=b"gitdir: "):
    """Follow a Git pointer file (`.git` or `commondir`) without losing symlink hops."""
    ptr_id = file_id(path, optional=True)
    if not (isinstance(ptr_id[1], tuple) and ptr_id[1][0] == "file"):
        return ptr_id, None, None
    try:
        linfo_id, _, data = _read_regular_ref(ptr_id[1][1])
        target = gitcall.retention.git_pointer(base, data.partition(b"\0")[0], prefix)
    except (OSError, ValueError, config.Error):
        raise config.Error(f"cannot read Git directory in {wt}") from None
    if linfo_id != ptr_id[1][2]:
        raise config.Error("origin changed")
    return ptr_id, target, file_id(target, optional=True)


def _env_var(env, name):
    """Effective value of `name` in Git's child environment, or None if unset."""
    return env[name] if env is not None and name in env else os.environ.get(name)


def _system_config(wt, base, env):
    """System config file reported by the selected `git` binary, or None when disabled."""
    try:
        if not base.is_dir():
            return None
    except OSError:
        raise config.Error(f"cannot read origin config in {wt}") from None
    code, out, err = gitcall.tool_run(["git", "-C", str(wt), "var", "GIT_CONFIG_SYSTEM"],
                                      env=env, decode=bytes)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(f"git var stopped in {wt}")
    if code == 0 and out.endswith(b"\n"):
        raw = out.removesuffix(b"\n")
        return base / os.fsdecode(raw) if raw else None
    if code == 1 and not out:
        return None
    if code == 129:
        # Older Git resolves the editor argument, losing symlinks or failing on a
        # missing parent. Read the wrapper's environment inside Git first. Only the
        # compiled default needs an editor. Prefer Git's own helpers over the
        # wrapper and check that Git will use printf before asking for the path.
        probe = r"""alias.ak-system-config=!f() {
            printf '%s\0' "$GIT_CONFIG_NOSYSTEM"
            if test "${GIT_CONFIG_SYSTEM+set}"; then
                printf '%s' "$GIT_CONFIG_SYSTEM"
            else
                helpers=$(unset GIT_EXEC_PATH; git --exec-path) || exit 1
                PATH="$helpers:$PATH"
                export GIT_EDITOR='printf %s'
                test "$(git var GIT_EDITOR)" = "$GIT_EDITOR" && git config "$@"
            fi
        }; f"""
        out = _origin_git(wt, env, "-c", probe, "ak-system-config", "--system", "--edit")
        nosys, sep, raw = out.partition(b"\0")
        if not sep:
            raise config.Error(f"cannot read origin config in {wt}")
        if not raw:
            return None
        if nosys and _origin_git(wt, env, "config", "--file", os.devnull, "--bool", "--default",
                                 os.fsdecode(nosys), "--get", "a.b") == b"true\n":
            return None
        # Git folds .. before following links unless it would back past the start.
        path = os.fsdecode(raw)
        if ".." not in Path(os.path.normpath(path.lstrip("/"))).parts:
            path = os.path.normpath(path)
        return base / path
    raise config.Error(f"cannot read origin config in {wt}")


def _top_level_configs(wt, base, env, common_path):
    """Top-level Git config files Git reads even when empty or absent."""
    paths = []
    if (system := _system_config(wt, base, env)) is not None:
        paths.append(system)
    global_cfg = _env_var(env, "GIT_CONFIG_GLOBAL")
    if global_cfg is not None:
        if global_cfg:
            paths.append(base / global_cfg)
    else:
        xdg = _env_var(env, "XDG_CONFIG_HOME")
        home = _env_var(env, "HOME")
        if xdg:
            paths.append(base / xdg / "git/config")
        elif home is not None:
            paths.append(base / f"{home}/.config/git/config")
        if home is not None:
            paths.append(base / f"{home}/.gitconfig")
    if common_path is not None:
        paths.append(common_path / "config")
    return paths


def _worktree_config_enabled(entries):
    """Whether any listed `extensions.worktreeconfig` entry can enable `config.worktree`."""
    for entry in entries[1::2]:
        key, sep, value = entry.partition(b"\n")
        if key == b"extensions.worktreeconfig" and (
            not sep or value.strip().lower() not in (b"", b"0", b"false", b"no", b"off")
        ):
            return True
    return False


def _origin_settings(wt, env, *, for_push):
    # With only remote.origin.fetch, get-url prints "origin" and ls-remote can
    # read ./origin. That path is legitimate when the URL is explicitly "origin".
    url = _origin_git(wt, env, "remote", "get-url", "origin")
    # ls-remote uses the fetch URL. Let Git resolve pushurl and pushInsteadOf for leases.
    destination = _origin_git(wt, env, "remote", "get-url", "--push", "origin") if for_push else url
    raw = _origin_git(wt, env, "config", "--null", "--show-origin", "--list")
    if (raw and not raw.endswith(b"\0")) or len(entries := raw.split(b"\0")[:-1]) % 2:
        raise config.Error(f"incomplete git config listing in {wt}")
    configured = [entry.partition(b"\n")[2] for entry in entries[1::2]
                  if entry.startswith(b"remote.origin.url\n")]
    if not configured or not configured[-1].strip() or not url.strip() or not destination.strip():
        raise config.Error(f"origin URL is empty in {wt}")
    # Git replaces files on write. Check their identities and change times so
    # an unset/add of the same URL or its include still invalidates the read.
    base = Path(wt).absolute()

    def file_id(path, *, optional=False):
        try:
            return _config_file_id(path, optional=optional)
        except (OSError, ValueError):
            raise config.Error(f"cannot read Git config file in {wt}") from None

    prefix = None

    def get_prefix():
        nonlocal prefix
        if prefix is None:
            out = _origin_git(wt, env, "config", "--file", os.devnull, "--null",
                              "--path", "--default", "%(prefix)/", "--get", "a.b")
            if not out.endswith(b"\0"):
                raise config.Error(f"cannot read origin config in {wt}")
            prefix = os.fsdecode(out.removesuffix(b"\0"))
        return prefix

    files = {}
    for source in set(entries[::2]):
        if source.startswith(b"file:"):
            path = base / os.fsdecode(source.removeprefix(b"file:"))
            files[path] = file_id(path)
    for source, entry in zip(entries[::2], entries[1::2]):
        if (inc := _include_path(source, base, entry, get_prefix)) is not None and inc not in files:
            files[inc] = file_id(inc, optional=True)
    try:
        onbranch = (_onbranch_inputs(wt, env) if any((k := e.partition(b"\n")[0]).startswith(b"includeif.onbranch:")
                    and k.endswith(b".path") for e in entries[1::2]) else None)
    except OSError:
        raise config.Error(f"cannot read ref storage in {wt}") from None

    def git_pointers():
        dot_id, gitdir_path, gitdir_id = _read_git_pointer(base, base / ".git", file_id, wt)
        dir_id = gitdir_id if gitdir_path is not None else dot_id
        cd_ptr = (
            _read_git_pointer(dir_id[1][1], (gitdir_path or base / ".git") / "commondir", file_id, wt, b"")
            if isinstance(dir_id[1], tuple) and dir_id[1][0] == "dir"
            else None
        )
        common_path = (
            cd_ptr[1] if cd_ptr is not None and cd_ptr[1] is not None
            else (gitdir_path or base / ".git")
            if isinstance(dir_id[1], tuple) and dir_id[1][0] == "dir"
            else None
        )
        return (dot_id, gitdir_id, cd_ptr), common_path

    pointers, common_path = git_pointers()
    for path in _top_level_configs(wt, base, env, common_path):
        if path not in files:
            files[path] = file_id(path, optional=True)
    worktree = None
    if _worktree_config_enabled(entries):
        if onbranch is not None:
            own = onbranch[0]
        else:
            try:
                own = gitcall.git_dir(wt, env=env)
            except gitcall.Stopped:
                raise gitcall.Stopped(f"git rev-parse stopped in {wt}") from None
            except config.Error:
                raise config.Error(f"cannot read Git directory in {wt}") from None
        wt_cfg = own / "config.worktree"
        if wt_cfg not in files:
            files[wt_cfg] = file_id(wt_cfg, optional=True)
        worktree = own
    # Finding the remaining paths can run Git after we sampled the active config and layout.
    if (any(file_id(path, optional=True) != before for path, before in files.items())
            or git_pointers()[0] != pointers
            or (onbranch is not None and _onbranch_changed(wt, onbranch))):
        raise config.Error("origin changed")
    return url, destination, configured, files, onbranch, (*pointers, worktree)


def _push_source(env, url):
    # Keep the URL out of argv. Prefix it for this call so Git's one insteadOf
    # rewrite removes the prefix instead of rewriting the resolved address again.
    source = "ak-push-" + secrets.token_hex(16)
    address = os.fsdecode(url.removesuffix(b"\n"))
    n = int(gitcall.call_env(env).get("GIT_CONFIG_COUNT") or 0)
    return source, {**env, "GIT_CONFIG_COUNT": str(n + 2),
                    f"GIT_CONFIG_KEY_{n}": f"remote.{source}.url",
                    f"GIT_CONFIG_VALUE_{n}": source + address,
                    f"GIT_CONFIG_KEY_{n + 1}": "url..insteadOf",
                    f"GIT_CONFIG_VALUE_{n + 1}": source}


def _packed_terminal(before, after):
    b, a = before[4], after[4]
    return (b is not None and a is not None and before[:4] == after[:4] and before[5] == after[5]
            and b[:6] == a[:6] and b[2] == "files" and b[6][:-1] == a[6][:-1]
            and b[6][-1][:2] == (b[3], "file") and a[6][-1][:2] == (a[3], "absent"))


def origin_branch_sha(wt, ref, *, for_push=False, fetch=False):
    """Read origin's exact branch tip, optionally fetching its objects without publishing a ref."""
    from . import deliver  # here, not at the top: deliver imports transitions
    if not isinstance(wt, (str, os.PathLike)) or not str(wt):
        raise config.Error("missing checkout")
    if not isinstance(ref, str) or not ref.startswith("origin/"):
        raise config.Error(f"invalid origin ref: {ref!r}")
    branch = ref.removeprefix("origin/")
    if not deliver._head_ref(branch):
        raise config.Error(f"invalid origin ref: {ref!r}")

    env, head, repacked = gitcall.base_env(wt), f"refs/heads/{branch}", False
    origin = _origin_settings(wt, env, for_push=for_push)
    url, destination = origin[:2]
    source, read_env = ("origin", env) if url == destination else _push_source(env, destination)

    def same_origin():
        nonlocal repacked
        current = _origin_settings(wt, env, for_push=for_push)
        if current != origin:
            repacked = not fetch and not repacked and _packed_terminal(origin, current)
            raise config.Error("origin changed")

    def advertised():
        try:
            rc, sha, _ = deliver.remote_tip(wt, source, head, env=read_env, before_retry=same_origin)
        except gitcall.Stopped:
            raise gitcall.Stopped(f"git ls-remote stopped in {wt}") from None
        same_origin()
        if rc == 0 and sha is None and (for_push or fetch):
            if for_push:
                return ""
            raise config.Error(f"{ref} does not exist on origin; nothing to merge into")
        if rc != 0 or not isinstance(sha, str) or not deliver._COMMIT_OID.fullmatch(sha):
            raise config.Error(f"cannot read a commit for {ref} from origin")
        return sha

    try:
        tip = advertised()
    except config.Error:
        if not repacked:
            raise
        origin = _origin_settings(wt, env, for_push=for_push)
        tip = advertised()
    if not fetch:
        return tip

    def confirm():
        same_origin()
        if advertised() != tip:
            raise config.Error(f"{ref} changed during fetch")

    # A tracking ref can be another worktree's alias, even if it was direct a moment ago.
    try:
        rc, out = gitcall.fetch(wt, "origin", "--no-write-fetch-head", "--no-tags", "--no-prune",
                                "--no-recurse-submodules", "--no-auto-maintenance", "--refmap=", head, env=env, before_retry=confirm)
    except gitcall._FetchTimeout:
        raise
    except gitcall.Stopped:
        raise gitcall.Stopped(f"git fetch stopped in {wt}") from None
    confirm()   # Even a failed fetch may mean the branch disappeared.
    if rc:
        raise config.Error(f"git fetch origin failed: {gitcall.fetch_diagnostic(out, env)[-400:]}")
    return tip


def upstream_sha(wt, ref):
    """What `ref` points at on origin now, or None when that cannot be read."""
    try:
        return origin_branch_sha(wt, ref)
    except (config.Error, OSError):
        return None


def landing_line(state):
    """The repository lock named by a waiting line member."""
    wait = state.get("waiting_on")
    return wait.get("line") if state.get("state") == "waiting" and isinstance(wait, dict) else None


def unfinished(state, records=None, index=None):
    """Runs that still own an active seat or await an explicit recovery decision.

    A run a later merged run replaced is neither: its work is done, elsewhere.
    `records` is an iterable of states already read, `index` a `supersession_index`
    over them; without either supersession is not read.
    """
    if state.get("state") in run_record.ACTIVE:
        return True
    if not (needs_recovery(state) and not state.get("recovery_acknowledged_at")):
        return False
    if records is None and index is None:
        return True
    return not is_superseded(state, records, index, merged_only=True)


def queued(run_dir):
    """The background launch receipt, possibly already holding its slot."""
    try:
        with run_record.recovery_lock(run_dir):
            state = run_record.read_state(run_dir)
            return (state.get("state") == "queued" or
                    (state.get("state") == "running" and state.get("pid") == os.getpid()
                     and state.get("slot_waiting") is False))
    except (OSError, ValueError, AttributeError):
        return False


PR_PARTS = re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)/?$")


def pr_key(url):
    """One pull request's identity, however its URL was spelled: owner and repository
    case-folded, a trailing slash ignored; None for no pull request URL."""
    found = PR_PARTS.match((url or "").strip()) if isinstance(url, str) else None
    return (found.group(1).lower(), found.group(2).lower(), found.group(3)) if found else None


def same_repo(a, b):
    """Whether two recorded checkouts name the same repository."""
    try:
        return bool(a) and bool(b) and Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def change_of(state):
    """The change a run belongs to: the id it inherited at a `from:` launch, else its own."""
    return state.get("change") or state.get("run_id")


def change_name(state):
    """The name a run's change is recorded under: the pull request it reviews, as
    `owner/repo#n` however its URL was spelled (`pr_key`), else its change (`change_of`)."""
    key = pr_key(state.get("review_pr"))
    return f"{key[0]}/{key[1]}#{key[2]}" if key else change_of(state)


def change_on(branch, repo, exclude=None):
    """The change a launch `from:` that branch continues: the change of the newest run of that
    repository that ak cut the branch for and whose branch is still there, or None when the
    name is free and the launch is a new change.  A branch name is not a change: a merge, a
    stop without `--keep` or a session's end takes the branch (`record.branch_gone`) and the
    next task of that title gets the name back, and a run working in the repository itself
    (`--no-worktree`) is on whatever branch was checked out and owns none."""
    owner = None
    for run_dir in run_record.run_dirs():
        if exclude is not None and run_dir.name == Path(exclude).name:
            continue
        state = run_record.read_state(run_dir)
        if (state and state.get("branch") == branch and state.get("worktree") and state.get("repo")
                and Path(state["worktree"]) != Path(state["repo"]) and same_repo(state["repo"], repo)
                and not run_record.branch_gone(state)
                and (owner is None or run_dir.name > owner["run_id"])):
            owner = {**state, "run_id": run_dir.name}
    return change_of(owner) if owner else None


def rounds_spent(state, reserved=True):
    """The review rounds a run spent: those with a verdict recorded (`round_summaries`), and,
    while `reserved`, the one under way on a run still going -- from its first step
    (`step_round`, which `Loop.step` records as the round begins) or its pending review --
    spent the moment it starts so no other run of the change takes it too.  That one comes
    back should its run end without a verdict, so `reserved=False` counts what recorded
    reviews alone spent."""
    if run_record.review_off(state):
        return 0
    recorded = len(state.get("round_summaries") or [])
    pending = state.get("review_pending")
    begun = max(state.get("step_round") or 0,
                (pending.get("round") or 0) if isinstance(pending, dict) else 0)
    return recorded + (1 if reserved and begun > recorded and going(state) else 0)


def spent_line(spent, runs, what, budget):
    """Why no round is left: the one wording of a spent budget, wherever it is refused."""
    return (f"{spent} review rounds spent on {what} across {runs} run{'s' if runs != 1 else ''}: "
            f"{budget} per pull request is the budget; split or redesign it")


def rounds_spent_elsewhere(*, pr=None, change=None, exclude=None, reserved=True):
    """(the review rounds other runs spent on that pull request or on that change, how many
    runs spent them): the budget is the change's, not the run's, so a relaunch inherits what
    was spent on it.

    A round counts once its verdict was recorded, or, while `reserved`, from its start on a
    run still going (`rounds_spent`).  A run is on the change it carries (`change_of`), so every run launched
    `from:` a branch of the change, however far down, owes the rounds of every other; and on
    its pull request, whatever the spelling of its URL.  The run itself (`exclude`) counts
    for nothing.  Read-only.
    """
    counted = [rounds for state in runs_on(pr=pr, change=change, exclude=exclude)
               if (rounds := rounds_spent(state, reserved))]
    return sum(counted), len(counted)


def runs_on(*, pr=None, change=None, exclude=None):
    """The records of the runs on that pull request, whatever the spelling of its URL, or on
    that change (`change_of`), but the run `exclude` names: each every reader's (`read_state`),
    keeping unrelated receipts compact so lookups retain whole records only for matches."""
    wanted = pr_key(pr)
    if wanted is None and change is None:
        return
    for _, state in run_record.matching(
            lambda state: (change is not None and change_of(state) == change)
                          or (wanted is not None and wanted in pr_keys(state)),
            exclude=exclude):
        yield state


def pr_keys(state):
    """The pull requests a run is on (`pr_key`): a task run keeps its own in `pr`, a review
    in `review_pr`."""
    return {pr_key(state.get("pr")), pr_key(state.get("review_pr"))} - {None}


def change_reviewed(*, pr=None, change=None, passed=False):
    """Whether a review of that pull request or change handed in its verdict, with `passed` a PASS
    (`round_summaries`), on any run of it (`runs_on`): a round under way holds its place in the
    budget (`rounds_spent`), but no reviewer has judged the change yet."""
    return any(not passed or row.get("verdict") == "PASS" for state in runs_on(pr=pr, change=change)
               for row in state.get("round_summaries") or ())


def round_budget(asked, budget, *, pr=None, change=None, exclude=None, what, own=0, reserved=True):
    """(the rounds this run may still have, None), or (0, why) once the change's budget is
    spent: `asked` less what the other runs (`exclude` names this one) spent on the same pull
    request or change and less this run's `own`, `budget` rounds in all.  The one
    reading of the budget: a launch, a resume, the way on from a FAIL and every round as it
    is spent read it here; `reserved=False` leaves out the rounds still under way
    (`rounds_spent`), asking whether recorded reviews alone spent it."""
    if budget == 0:
        return 0, None
    spent, runs = rounds_spent_elsewhere(pr=pr, change=change, exclude=exclude, reserved=reserved)
    left = min(asked, budget - spent - own)
    if left < 1:
        return 0, spent_line(spent + own, runs + (1 if own else 0), what, budget)
    return left, None


def change_budget(state, run_dir, asked, own=0):
    """`round_budget` for a run's own pull request or change: the one place a record is
    read into its arguments."""
    return round_budget(asked, run_record.policy_of(state)["review_rounds"],
                        pr=state.get("pr") or state.get("review_pr"),
                        change=change_of(state), exclude=run_dir, what="this change", own=own)


def lineage_cap(state, run_dir):
    """The rounds that run may have in all: the change's budget less what other runs spent."""
    return change_budget(state, run_dir, run_record.policy_of(state)["review_rounds"])[0]


def change_spent(state):
    """Whether a launch `from:` that run's branch would be refused, every review of its change
    spent.  A budget that cannot be read may have one left, and somebody else's pull request has none."""
    if state.get("review_pr") and not state.get("own_pr"):
        return False
    try:
        own = rounds_spent(state, reserved=False)
        if 0 < run_record.kept_policy(state).get("review_rounds", 0) <= own:
            return True
        return change_budget(state, config.RUNS / (state.get("run_id") or "-"), 1, own)[1] is not None
    except config.Error:
        return False


def allowed_rounds(lp):
    """The rounds this run may spend in all, read again as each is spent: its own budget, and
    never past what its change has left across its runs (`lineage_cap`), which another run of
    the change may have spent meanwhile."""
    return min(lp.rounds, lineage_cap(lp.state, lp.run_dir))


def extra_round(state, rnd):
    """Whether a task's run, or a review of a seat's own pull request, may spend its round
    `rnd` past its `review_rounds`, read from its own record alone: before `rnd` it recorded at
    least `review_rounds` rounds itself and fewer than `review_rounds + extra_rounds`, its last
    review before `rnd`, a landing's (`landing_review`) included, leaving two or fewer blocking
    findings, the counts where another round costs less per merged change than starting over
    (`config.POLICY`), and fewer than end it (`rescope`).  A
    run that recorded fewer -- a relaunch, a `--rounds` below the budget, a change two runs
    shared -- ends as ever; a review of somebody else's pull request has none, nor has a seat's
    own past a round that passed: what its seat pushed since goes back to it."""
    if run_record.review_off(state):
        return False
    numbers = run_record.policy_of(state)
    before = (state.get("round_summaries") or [])[:rnd - 1]
    recorded = (before or [{}])[-1]
    landing = state.get("landing_review") or {}
    last = landing if landing.get("round") == len(before) else recorded
    return ((state.get("own_pr") or not state.get("review_pr"))
            and numbers["review_rounds"] <= len(before) < numbers["review_rounds"] + numbers["extra_rounds"]
            and last.get("finding_count") in (0, 1, 2) and not rescope(state, last)
            and not (state.get("own_pr") and recorded.get("verdict") == "PASS"))


def record_round(lp, row):
    """Record a review's round `row` with its rescoping decision (`_rescope`), made once as it is
    recorded, a decision to go on kept as None: whatever reads it later (`rescope`) reads that
    decision, never one a later rule or number would make of the same review."""
    lp.state["round_summaries"].append({**row, "rescope": _rescope(lp.state, row["finding_count"])})
    if rescope(lp.state):
        # its budget ends at the rounds it recorded, so whatever asks whether a run's
        # rounds are spent says yes, `round_allowed` and `settle_pr_round` saying why
        lp.rounds = lp.state["rounds"] = len(lp.state["round_summaries"])


def rescope(state, row=None):
    """Why a run spends no further round after its recorded review `row` (its last when omitted),
    else None: the decision that review kept (`record_round`), never an earlier review's.  A row
    an older ak recorded keeps none, and is decided on its blocking findings as that ak did."""
    if row is None:
        row = (state.get("round_summaries") or [{}])[-1]
    return row["rescope"] if "rescope" in row else _rescope(state, row.get("finding_count") or 0)


def _rescope(state, count):
    """Why a review leaving `count` blocking findings ends its run, else None: at its
    `rescope_findings` or past it, another round almost never merges (`config.POLICY`).  A review
    of somebody else's pull request goes on as ever.  The number is read off the record alone,
    ak's default for one from before it: a finished review never waits on the host's config."""
    number = run_record.kept_policy(state).get("rescope_findings", config.POLICY["rescope_findings"][0])
    if (state.get("review_pr") and not state.get("own_pr")) or not 0 < number <= count:
        return None
    return (f"The review left {count} blocking finding{'s' * (count != 1)}, at or past "
            f"rescope_findings = {number}: rescope the task.")


def recorded_rescope(state):
    """A failed run's saved stop settles the next step even on a partial receipt."""
    if state.get("state") != "fail":
        return None
    rows = state.get("round_summaries")
    last = rows[-1] if isinstance(rows, list) and rows else None
    return last.get("rescope") if isinstance(last, dict) else None


def rescoped(state):
    """Why a run that ended failed is carried on by nothing, else None: its last recorded review
    ended it for rescoping (`rescope`), so neither its result (`continue_line`) nor a
    resume (`run.resume_run`) hands it more rounds, whichever version ended it
    (`versions.pinned`).  A run an older ak resumed past that round counts its later one."""
    return state.get("state") == "fail" and rescope(state) or None


def round_allowed(lp):
    """Whether this run may spend another round: an extra one its own record opens
    (`extra_round`), else one of its own left and one left on its change across its runs
    (`change_budget`, counting the rounds it spent itself).  Past the change's with rounds of
    its own left, the run ends blocked with the reason, so its seat hears it: the task is what
    changes, split or redesigned, and nothing a resume could spend.  One its last review cut
    (`roundloop.review`) says why as it ends, a loop resumed after the cut too."""
    if run_record.review_off(lp.state):
        return lp.rnd < 1
    if why := rescope(lp.state):
        lp.rounds = lp.state["rounds"] = len(lp.state["round_summaries"])
        lp.state["error"] = why
        lp.log(why)
        return False
    if extra_round(lp.state, lp.rnd + 1):
        return True
    if lp.rnd >= lp.rounds:
        return False
    left, why = change_budget(lp.state, lp.run_dir, lp.rounds, own=lp.rnd)
    if left < 1:
        lp.log(f"BLOCKED {why}")
        raise turns.Blocked(why, f"## Blocked\n\n{why}")
    return True


def reviewer_transport_dead(error):
    """Whether an `exhausted` run is off a reviewer's transport deaths, and only that.

    The transport half of `job_transport_exhausted`: the reviewer died on API or
    transport errors, with the meters still healthy.  A reviewer that twice answered
    without a verdict is not dead -- it is stuck, and another lap at the tick's pace
    will not unstick it -- so only this half resumes a run outside a job.
    """
    return isinstance(error, str) and "API/transport errors" in error
