"""The project's own tests a round runs once its reviewer passed it (`roundloop.chosen_tests`):
those its change edits, then those most likely to catch what it breaks in the time allowed,
and on a landing repair, alerts from the failed batch that fit the time left.

It hides which they are.  First each file the change adds or edits (`suite_times.origins`) that
the project's time record (`suite_times`) times, whole or in parts, handed whole as the record
spells it -- or by its new path as git names it for a renamed file whose old path the record
names as git does; a test file the change adds has no time yet: the task's own check names it,
and landing runs it. Failures count for the name the record times, else its file's for a
runner that times a file and names the test that failed (`tests/a.py::test_b`). The highest
scores go first, quickest then by name on ties, as many as fit in one piece of the suite, at
most LONGEST: the median piece of the latest landing check that ran it whole, or its slowest
entry's time for a suite that runs uncut or no landing ran whole in pieces yet.  A test taken by
its own name whose file is taken too is not handed, as the file runs it; its time goes to no
other.
Left out are one the record times by neither name, one whose file is gone, and one the
target is red on now by its landing line's record (`land.red_tests`), a file by a test of it,
which no round can fix, an edited one too (a renamed one by its old name): the change's own edits
to it are checked by the whole suite at landing; one it was red on and repaired runs again.  A
project with no record runs none: only a runner that reports to ak keeps one, and nothing is
declared.  The whole suite runs at landing alone (10 Nov 2026); on 3-16 Nov a replay costing 2.0-2.5% of it would have caught
62-67% of the reds a landing blamed on a change, each of which ran its whole stack's suite again
(16 Nov 2026), though that replay also ran every test file the change adds and a fixed list of
whole-repository checks, neither guaranteed by this set.
"""

from collections import Counter
import contextlib
from decimal import Decimal, localcontext
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import stat
import tempfile
import time
from types import SimpleNamespace

from . import (alike_tests, batch_replay, config, delivery_latency, gitcall, history, landing_history,
               record, suite_times, verification_delta, verification_patterns, verification_repair)

WINDOW = batch_replay.WINDOW
# The most recorded seconds of them a round runs, however long a piece of the suite takes.  A piece
# takes longer the busier the host is, so sets as long as one made a busy host busier: on 25 Dec
# 2026 a piece took half an hour, and 9 of 14 working runs stood in their sets.  Of the 145 sets
# that met a red in the 21 days before, 78% had within 5 recorded minutes, 91% within 10; what a
# set leaves out, the whole suite runs.
LONGEST = 300
BEHIND_SHARE = 8    # first step of a suite behind merges fits an eighth of recorded time
_HEX_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_HINT_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_WORD_RUN = re.compile(r"\w+")


def _now():
    """The time WINDOW ends at.  An answer key names its clock in `AK_ROUND_CLOCK`, a file of Unix
    seconds; unset, the real clock."""
    clock = os.environ.get("AK_ROUND_CLOCK")
    return float(Path(clock).read_text()) if clock else time.time()


def _files(tests):
    return {test.partition("::")[0] for test in tests}


def _finite(value, non_negative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and (not non_negative or number >= 0) else None


def _regular(checkout, name):
    path = Path(checkout)
    try:
        for part in name.split("/"):
            path /= part
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                return False
        return stat.S_ISREG(mode)
    except OSError:
        return False


def _repair_alerts(lp, line, now, times, excluded, remaining, *, fixed=True, allow=None):
    """A shared label ties the repair to the batch. Any other alert is only a reason to rerun."""
    from . import prompts

    wait = lp.state.get("waiting_on")
    done = wait.get("fixed") if isinstance(wait, dict) else None
    if (not 0 < remaining < math.inf or not isinstance(wait, dict)
            or (done is not True if fixed else done is not False and done is not None)):
        return []
    fix = wait.get("fix")
    if not isinstance(fix, dict) or fix.get("command") != line:
        return []
    tests, excused = fix.get("tests"), fix.get("excused", [])
    if (not isinstance(tests, list) or not tests or not isinstance(excused, list)
            or max(len(tests), len(excused)) > verification_patterns.MAX_TESTS
            or any(not isinstance(s, str) or len(s) > landing_history._TEST_BYTES for s in excused)):
        return []
    anchors = landing_history._digests(tests)
    labels = set(verification_repair.labels(wait["line"], lp.state["run_id"], line, now))
    if labels.isdisjoint(anchors):
        return []
    # A generated file can reappear where HEAD removed a test.
    changed = prompts.changed_paths(lp, "HEAD")
    if len(changed) > verification_patterns.MAX_CHANGED:
        return []
    skip = excluded | _files(excused) | set(changed)
    if not fixed:
        root = Path(lp.wt).resolve(strict=True)
        skip |= set(tests) | _files(tests)
        for name in _files(tests):
            with contextlib.suppress(OSError, RuntimeError):
                skip.add(os.path.relpath((root / name).resolve(strict=True), root))
    ranked = sorted((cost, name) for name, cost in times.items()
                    if name not in skip and record.finite_number(cost) and cost > 0
                    and len(name) <= landing_history._TEST_BYTES and landing_history._label(name)
                    and not re.search(r"[\s:\\]", name) and (allow is None or allow(name))
                    and hashlib.sha256(name.encode()).hexdigest() in labels)
    files = (name for _, name in ranked if _regular(lp.wt, name))
    cap = Decimal(str(min(delivery_latency.TARGETS)))
    return landing_history._related(files, times, min(remaining, cap))


def repair_observations(lp):
    """Other nonflaky batch alerts from the failed integration, for the first landing fixer."""
    from . import deliver, gate, land  # here, not at the top: they reach roundloop

    try:
        state = getattr(lp, "state", None)
        wait = state.get("waiting_on") if isinstance(state, dict) else None
        if getattr(lp, "scratch", False) or not isinstance(wait, dict):
            return ""
        done, fix = wait.get("fixed"), wait.get("fix")
        line = fix.get("command") if isinstance(fix, dict) else None
        wait_line, run_id, target = wait.get("line"), state.get("run_id"), state.get("target_sha")
        wt, upstream, base = (getattr(lp, k, None) for k in ("wt", "upstream", "base_sha"))
        if ((done is not False and done is not None)
                or not all(isinstance(v, str) and v for v in (line, wait_line, run_id, upstream))
                or wait_line in (".", "..") or "/" in wait_line or not gate.names_shard(line)
                or not all(isinstance(s, str) and _HEX_SHA.fullmatch(s) for s in (target, base))
                or not isinstance(wt, (str, os.PathLike))):
            return ""
        turn = deliver.turn_path(lp, upstream)
        if (not isinstance(turn, Path) or turn.name != wait_line
                or gitcall.in_progress(wt, *gitcall.STOPS)
                or gitcall.declared_suite(wt, upstream, ref=target) != line):
            return ""
        tree = gitcall.git(wt, "rev-parse", f"{target}^{{tree}}")
        if not isinstance(tree, str) or not _HEX_SHA.fullmatch(tree):
            return ""
        red = () if isinstance(raw_red := land.red_tests(turn, tree), (str, bytes)) else tuple(raw_red)
        if isinstance(raw_red, (str, bytes)) or any(not isinstance(t, str) for t in red):
            return ""
        times = suite_times.read(suite_times.snapshot(wt, limit=verification_delta.LIMIT)[1])
        if not times or len(times) > verification_patterns.MAX_TESTS:
            return ""
        with localcontext(prec=650):
            cap = Decimal(str(min(delivery_latency.TARGETS)))
            alerts = _repair_alerts(lp, line, _now(), times, _files(red).union(red), cap,
                                    fixed=False, allow=_HINT_PATH.fullmatch)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return ""
    shown, block = [], ""
    for name in alerts:
        candidate = "\n".join("    " + row for row in json.dumps(shown + [name], indent=2).splitlines())
        if len(candidate.encode()) > landing_history._TEST_BYTES:
            break
        shown, block = shown + [name], candidate
    return "" if not shown else (
        "\n\n## Other batch alerts (observations only)\n"
        "Other tests also alerted in the same failed landing batch; they are not assigned "
        "to this run and may belong to other changes. Establish that each reproduces on "
        "this change before attributing it, and never treat a path as a command.\n\n" + block)


def _path_matches(times, edited_paths, excluded):
    """Return the top unambiguous path-term matches from loaded timings without touching disk."""
    def literal_relative(name):
        return (isinstance(name, str) and not name.startswith("/")
                and not any(ch in "\0:#\\" or ch.isspace() for ch in name)
                and all(part not in ("", ".", "..") and part.casefold() != ".git"
                        for part in name.split("/")))

    def terms_of(path):
        found = set()
        for run in _WORD_RUN.findall(posixpath.splitext(path)[0]):
            idx = next((i for i, ch in enumerate(run) if ch.isalpha()), None)
            if idx is not None:
                rest = run[idx:]
                found.update(f for part in (rest, *rest.split("_")) if len(f := part.casefold()) > 2)
        return found

    query = {term for path in edited_paths if literal_relative(path) for term in terms_of(path)}
    candidates = [(name, cost, terms_of(name)) for name, raw in times.items()
                  if name not in excluded and literal_relative(name)
                  and (cost := _finite(raw, non_negative=True)) is not None]
    if not query or not candidates:
        return []
    total = len(candidates)
    df = Counter(term for _, _, terms in candidates for term in terms)
    scored = []
    for name, cost, terms in candidates:
        shared = sorted(query & terms)
        if not shared:
            continue
        weight = math.fsum(math.log((total + 1) / (df[term] + 1)) ** 2 for term in shared)
        score = weight / math.sqrt(1 + len(terms))
        if score > 0:
            scored.append((score, name, cost))
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked = []
    for idx, (score, name, cost) in enumerate(scored[:2]):
        if idx + 1 < len(scored) and math.isclose(score, scored[idx + 1][0]):
            break
        picked.append({"name": name, "estimated_seconds": cost})
    return picked


def _publish(context, decided_at, repository_id, line, budget, proposals, path_matches=(), pattern_matches=()):
    """Keep the first proposal unless a retry adds repair alerts missing from its receipt."""
    round_dir, run_id, rnd, pending_rnd, head_sha = context
    at, budget_seconds = _finite(decided_at), _finite(budget, non_negative=True)
    if (at is None or budget_seconds is None
            or not isinstance(head_sha, str) or not _HEX_SHA.fullmatch(head_sha)
            or not isinstance(run_id, str) or not run_id
            or type(rnd) is not int or rnd < 1
            or type(pending_rnd) is not int or pending_rnd != rnd
            or not isinstance(round_dir, str) or not round_dir):
        return
    dest, tmp, seen, items = Path(round_dir) / f"selection-{head_sha}.json", None, set(), []
    for name, reason, cost in proposals:
        if name not in seen:
            seen.add(name)
            items.append({"name": name, "reason": reason,
                          "estimated_seconds": _finite(cost, non_negative=True)})
    try:
        if refresh := os.path.lexists(dest):
            alerts = [item for item in items if item["reason"] == "repair_batch_alert"]
            if not alerts:
                return
            previous = json.loads(config.read_regular(dest, verification_patterns.MAX_BYTES))
            if all(item in previous["tests"] for item in alerts):
                return
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": run_id, "round": rnd, "head_sha": head_sha, "decided_at": at,
            "repository_id": repository_id if isinstance(repository_id, str) and repository_id else None,
            "command_fingerprint": hashlib.sha256(line.encode()).hexdigest(),
            "budget_seconds": budget_seconds, "tests": items,
        }
        if path_matches:
            payload["path_matches"] = list(path_matches)
        if pattern_matches:
            payload["pattern_matches"] = list(pattern_matches)
        body = json.dumps(payload, sort_keys=True, allow_nan=False) + "\n"
        with tempfile.NamedTemporaryFile(
                dir=dest.parent, prefix=f".selection-{head_sha}-", suffix=".tmp",
                mode="w", encoding="utf-8", delete=False) as fh:
            tmp = fh.name
            fh.write(body)
        if refresh:
            os.replace(tmp, dest)
        else:
            os.link(tmp, dest)
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        return
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def _ranked(times, likeness, files, reds, past):
    def timed(test):
        return test if test in times else test.partition("::")[0]

    stops = {}
    for test, ids in reds.items():
        if (name := timed(test)) in times:
            stops.setdefault(name, set()).update(ids)

    counts = Counter(f for _, _, paths, _ in past for f in paths & files)
    rare = alike_tests.rarity(len(past), counts)
    shares = {}
    for run, test, paths, named in past:
        if (name := timed(test)) in times and (common := paths & files):
            share = math.fsum(rare[f] for f in common) / math.sqrt(1 + len(paths)) / named
            by_run = shares.setdefault(name, {})
            by_run[run] = max(by_run.get(run, 0), share)
    caught = {name: sum(sorted(runs.values())[-3:]) for name, runs in shares.items()}

    # Owner, 25 Dec 2026: "the longer a user uses AK with a repositories, like the better
    # it gets, like the system should learn what test to run". This replaces most landings
    # stopped first (4 Dec 2026, "Keep as built"). Runners still declare no quick checks.
    scores = Counter()
    for part in (likeness, caught, {name: len(ids) for name, ids in stops.items()}):
        if peak := max(part.values(), default=0):
            for name, value in part.items():
                scores[name] += value / peak
    return sorted(scores, key=lambda n: (-scores[n] / (1 + times[n]), times[n], n))


def _file_cost(times, key):
    if key in times:
        return Decimal(str(times[key])) if math.isfinite(times[key]) else Decimal("Infinity")
    return sum((Decimal(str(s)) for k, s in times.items()
                if k.startswith(f"{key}::") and math.isfinite(s)), Decimal(0))


def behind(wt, base_sha, repo, upstream, tip):
    """The likeliest tests for `base_sha...HEAD` in `wt`, as a round would choose (`chosen`),
    fitting an eighth of the suite's recorded time; `[]` where none fit or `suite_times.unreported`."""
    if not base_sha or suite_times.unreported(repo):
        return []
    lp = SimpleNamespace(wt=wt, base_sha=base_sha, upstream=upstream, scratch=False,
                         state={"repo": str(repo), "target_sha": tip})
    return (chosen(lp, share=BEHIND_SHARE) or (None, []))[1]


def chosen(lp, *, share=None):
    """(the target's `tests:` line, the tests of it the round runs), or None where the round has
    none to run or does not answer for this change: it answers for a task run and for the review
    of a seat's own PR (`own_pr`) with a checkout of its own (`worktrees.checkout_removable`),
    never for scratch or another's PR, and for a `--no-worktree` task run, which leaves out nothing
    on a target origin has none of.  For a file added or edited in place, a record's
    `./tests/a.py` is git's `tests/a.py`; for a renamed file, the record's name and git's old
    path are compared as text."""
    from . import deliver, gate, land, worktrees    # here, not at the top: they reach roundloop
    try:
        pending = lp.state.get("review_pending") if isinstance(lp.state, dict) else None
        commit = pending.get("reviewed_commit") if isinstance(pending, dict) else None
        raw_dir = getattr(lp, "round_dir", None)
        context = (os.fspath(raw_dir) if isinstance(raw_dir, (str, os.PathLike)) else None,
                   lp.state.get("run_id") if isinstance(lp.state, dict) else None,
                   getattr(lp, "rnd", None),
                   pending.get("round") if isinstance(pending, dict) else None,
                   commit.get("head_sha") if isinstance(commit, dict) else None)
    except Exception:
        context = None
    own = worktrees.checkout_removable(lp.state)
    if lp.scratch or (lp.state.get("review_pr") and not (lp.state.get("own_pr") and own)):
        return None
    line = gitcall.declared_suite(lp.wt, lp.upstream, ref=lp.state.get("target_sha"))
    repository_id, raw_times = suite_times.snapshot(lp.wt) if line else (None, "")
    times = suite_times.read(raw_times)
    if not times:
        return None
    origins = suite_times.origins(lp.wt, lp.base_sha)
    decided_at = _now()
    # History knows a project by the name its writer records, none for a folder with no UTF-8
    # spelling: such a one reads no history, never the rows of another recorded without a name.
    repo, since = history._repo_name(lp.state["repo"]), decided_at - WINDOW
    reds, piece, past = (history.round_audit(repo, since, lp.state.get("run_id"))
                         if repo is not None else ({}, None, []))
    # A run in the repository itself may aim at a branch origin has none of, which the line holds
    # red on nothing: it holds a target red only by a tree origin has.  `show-ref --verify` reads
    # that exact ref, never a tag however named; a git that stopped raises all the same.
    commit = lp.state.get("target_sha") or gitcall.git(
        lp.wt, "show-ref", "--verify", "--hash", f"refs/remotes/{lp.upstream}", check=own)
    tree = commit and gitcall.git(lp.wt, "rev-parse", f"{commit}^{{tree}}")
    red = land.red_tests(deliver.turn_path(lp, lp.upstream), tree) if tree else ()
    red_files = _files(red)
    held = red_files.union(red)
    # Owner, 6 Dec 2026, asked whether the quick set should still run an edited test file the
    # target is red on now: "Leave it out".  No round can fix what the target already fails; the
    # change's own edits to it are checked by the whole suite at landing.
    # Names are compared as the two records spell them: a red the line names otherwise than the
    # time record does (a `#` block of the file, `tests/a.sh` for `./tests/a.sh`) holds nothing
    # here and counts toward no stopper below.  Two builds that matched other spellings failed
    # review, on 4 and 7 Dec 2026, each fix opening another case (a `#` in a file's name, `..`,
    # links), and no project's records held such a name.  Owner, 8 Dec 2026, asked whether to
    # stop there: "Stop here".  ak's own records hold one since its `tests/smoke.sh` got a time
    # (9 Dec 2026, #4822): its blocks are red as `tests/smoke.sh#N`, which in the 14 days before
    # stopped 2 of 376 runs at landing and never held the target red.  A build that counted a
    # block for its timed script failed five review rounds on 10 Dec 2026, each on telling a
    # block from a file with a `#` in its name.  Owner, 11 Dec 2026, asked whether to stop there
    # for blocks among the stoppers too: "Stop here"; the whole suite at landing caught both.
    # A renamed file's old path is matched as git spells it, not normalized, for the same reason:
    # other spellings (`./`, `//`, `..`, links) left unhanded (owner's "Stop here").
    timed = _files(times)
    same = {new for new, old in origins.items() if old in (None, new)}
    renamed = {new: old for new, old in origins.items() if old not in (None, new)}
    moved = set(renamed.values())
    edited_in_place = {file for file in timed - held if os.path.normpath(file) in same}
    renamed_tests = {new for new, old in renamed.items() if old in timed}
    edited_renamed = {new for new in renamed_tests if renamed[new] not in held}
    # One piece of the suite: a suite cut finer runs fewer.  One the
    # target runs uncut, whatever it ran as before, or no landing ran whole in pieces yet, its
    # slowest entry's time: the finest piece it could be cut into, so the top score fits if any may.
    # Decimal keeps decimal-second times (e.g. 10.1 + 30.2 in 40.3) from dropping an exact fit.
    sharded = gate.names_shard(line)
    budget = (sum((Decimal(str(s)) for s in times.values() if math.isfinite(s)), Decimal(0)) / share
              if share else Decimal(str(min(LONGEST, piece if piece is not None and sharded
                                            else max(times.values())))))
    spent = Decimal(0)
    if share:
        tests = []
        # Behind merges, edited tests share the eighth budget so edits across merges never grow
        # the first step toward the whole suite.
        for name in sorted(edited_in_place | edited_renamed, key=lambda n: (
                _file_cost(times, renamed[n] if n in edited_renamed else n), n)):
            cost = _file_cost(times, renamed[name] if name in edited_renamed else name)
            if spent + cost <= budget:
                tests.append(name)
                spent += cost
    else:
        tests = sorted(edited_in_place | edited_renamed)
    proposals = [(name, "edited", None if name in edited_renamed else times.get(name))
                 for name in tests]

    files = alike_tests.changed_files(lp.wt, lp.base_sha)
    likeness = alike_tests.scores(lp.wt, lp.base_sha, times, files, renamed_tests)
    taken = {}
    for name in _ranked(times, likeness, files, reds, past):
        file = name.partition("::")[0]
        cost = Decimal(str(times[name]))
        # A compatibility symlink can leave a renamed file's old path on disk.
        if (spent + cost <= budget and name not in held and renamed.get(file) not in held
                and file not in tests and file not in moved
                and os.path.isfile(os.path.join(lp.wt, file))):
            taken[name] = cost
            spent += cost
    ranked = [name for name in taken if not ("::" in name and name.partition("::")[0] in taken)]
    tests += ranked
    proposals += [(name, "ranked", times[name]) for name in ranked]
    extra = []
    if sharded and lp.state.get("waiting_on") and len(times) <= verification_patterns.MAX_TESTS:
        try:
            root = Path(lp.wt).resolve(strict=True)
            covered_paths = {os.path.relpath((root / name).resolve(strict=True), root)
                             for name in _files(taken)}
            # Keep even the smallest float price when subtracting from the largest (1e-324 to 1e308).
            with localcontext(prec=650):
                remaining = budget - sum(taken.values())
                extra = _repair_alerts(lp, line, decided_at, times, held | covered_paths, remaining)
        except (gitcall.Stopped, record.StopRequested):
            raise
        except Exception:
            pass
        tests += extra
        proposals += [(name, "repair_batch_alert", times[name]) for name in extra]
    if context is not None and not share:
        try:
            excluded = (held | moved | origins.keys() | set(tests)
                        | _files(name for name, why, _ in proposals if why != "edited"))
            matches = _path_matches(times, origins.keys(), excluded)
        except (gitcall.Stopped, record.StopRequested):
            raise
        except Exception:
            matches = ()
        try:
            head = context[4]
            ready = (tree and isinstance(context[0], str) and context[0]
                     and isinstance(head, str) and _HEX_SHA.fullmatch(head)
                     and (extra or not os.path.lexists(Path(context[0]) / f"selection-{head}.json")))
            patterns = (verification_patterns.matches(
                lp.wt, tree, times, origins.keys(), held | moved) if ready else ())
        except (gitcall.Stopped, record.StopRequested):
            raise
        except Exception:
            patterns = ()
        _publish(context, decided_at, repository_id, line, budget, proposals, matches, patterns)
    return (line, tests) if tests else None
