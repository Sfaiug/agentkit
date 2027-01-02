"""What a reviewer is handed and how its hand-in is weighed.

The review contract: the diff and done-when output a reviewer reads, the findings a fixer is
handed, the replay of earlier findings on a later commit and where the fix left their lines,
the proofs ak runs itself for a finding, a follow-up or a dispute, and the words a fixer's
summary and a pull request's own description become in a prompt.  What a check printed is
read here into the line that names its first failure.
"""

import difflib
import io
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from . import (command_help, config, gitcall, hand_in, history, plan, record as run_record, task as taskfile,
               transitions, turns, worker)


DIFF_CAP = 300 * 1024


FOLLOWUPS = re.compile(r"^(#+)[ \t]*Follow-ups\b[^\n]*$", re.M | re.I)


NOTES = re.compile(r"^(#+)[ \t]*Notes\b[^\n]*$", re.M | re.I)


# What the loop itself adds to a done-when log, in its own words, after the commands have had
# their say: none is a command's output, and reading one as such would make a failure that
# never moved look new every round.  See `run_done_when`, `verify_work` and `final_check`.
LOOP_NOTE = re.compile(r"^(?:Checkout changed during |done-when: stopped after |outside files: "
                       r"|The suite is at its ceiling\."
                       r"|AGENTS\.md (?:is|could not be read|must not|front matter has) )")


# Where a suite, unittest, pytest or TAP names what failed: at the start of the line it says so
# on, long before the tally it ends with.  See `first_failure`.
FAILURE_LINE = re.compile(r"^(?:FAIL(?:ED)?|ERROR|not ok)\b")


HANDOVER = ("## Another model started this round\n"
            "{before} began this round and the work is yours from here. The checkout is the same "
            "one it was working in and may carry uncommitted edits of its own: read them, keep "
            "what is right, and finish the task below as if it were round one.")


def plan_context(seat):
    """The seat's open plan lines (`plan.open_lines`), for the review and the fixer of its own PR:
    the outcomes it set out to deliver, each with the check that proves it and the project it is
    on.  A line another run or job of the seat still serves is left out: it is the set a launch
    refuses to claim again (`run.claimed_plan_lines`), and that work lands on its own, so a
    finding for it would redo it inside this PR.  A review launched from no seat has no plan."""
    from . import run  # here, not at the top: run imports this module
    taken = run.claimed_plan_lines(seat)
    open_lines = [line for line in (plan.open_lines(seat) if seat else [])
                  if plan.link(plan.LINE.match(line)) not in taken]
    if not open_lines:
        return ""
    return ("## The plan this PR serves\nThe session's open plan lines, the outcomes it set "
            "out to deliver, each naming the project it is on:\n" + "\n".join(open_lines) + "\n")


def linked_outcome(state, task_body):
    """The task's linked plan outcome as shared worker context, or '' when none applies.

    Reads only the `plan_line` already held by the run for an ordinary repository task, without
    its written timestamp, and omits a duplicate when the outcome already appears verbatim in
    the saved task.
    """
    if state.get("scratch") or transitions.run_kind(state) != "task":
        return ""
    outcome = plan.link_outcome(state.get("plan_line"))
    if not outcome or outcome in (task_body or ""):
        return ""
    return ("\n\n## Plan outcome (context)\n"
            f"{outcome}\n\n"
            "Context only: the larger goal this task serves. "
            "The saved task above defines this change's scope and its requirement quotes.\n")


def decided_section(path):
    """Read only the task: the worker body also carries repository rules."""
    lines = taskfile.settled(path)
    if not lines:
        return ""
    return ("## Decided before the build\n"
            "These were decided before the build: hand in no finding against an Accepted line "
            "and no missing-work finding for a Not wanted line. They set what counts as "
            "asked-for; a defect a command shows stays a finding.\n\n"
            + "\n".join(lines) + "\n\n")


COMMIT_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def commit_sha(value):
    """Full Git commit object id (SHA-1 or SHA-256), else None."""
    return value if isinstance(value, str) and COMMIT_SHA.fullmatch(value) else None


def commit_pair(base, head):
    """Valid `(base_sha, head_sha)` pair from one Git hash length, else None."""
    base, head = commit_sha(base), commit_sha(head)
    if not base or not head or base == head or len(base) != len(head):
        return None
    return base, head


def _base_proof_commits(state):
    """Pinned `(base_sha, head_sha)` compared by the base proof, or None if missing/malformed."""
    commits = state.get("base_proof_commits")
    return commit_pair(commits.get("base_sha"), commits.get("head_sha")) if isinstance(commits, dict) else None


def _reviewed_head(state):
    """Commit SHA the current review judged, including `passed_head_sha` across a rebase."""
    review = state.get("review")
    if not isinstance(review, dict):
        return None
    raw = {key: review.get(key)
           for key in ("reviewed_head_sha", "head_sha", "passed_head_sha", "rebased_from")}
    shas = {key: commit_sha(val) for key, val in raw.items()}
    if any(raw[key] is not None and not shas[key] for key in raw):
        return None
    if "reviewed_head_sha" in review:
        return shas["reviewed_head_sha"]
    head, passed, rebased = shas["head_sha"], shas["passed_head_sha"], shas["rebased_from"]
    if rebased:
        return passed if passed and passed != head else rebased
    if passed and head and passed != head:
        return passed
    return head or passed


def base_proof_line(state):
    """What a run's result and PR say of its proof, or "" for a run that owes none."""
    if state.get("base_proof") == "proven":
        commits = _base_proof_commits(state)
        if commits is None:
            return ("base proof: a check failed on the old code and passed in a replay "
                    "(compared commits unknown)")
        base, head = commits
        reviewed = _reviewed_head(state)
        if reviewed == head:
            return "base proof: a check fails on the old code and passes with this change"
        which = f"earlier commit {head[:12]}" if reviewed else f"commit {head[:12]}"
        return f"base proof: a check failed on original base {base[:12]} and passed on {which}"
    if state.get("base_proof") == "owed":
        return f"base proof: none shown ({state.get('base_proof_note') or 'not tried yet'})"
    return ""


def review_files(round_dir):
    """Every reviewer answer one round left, oldest first; the last is the one it recorded.

    A round writes under `reviewer`, `reviewer-attemptN` when an unfinished review resumed,
    `reviewer-<model>` when the reviewer fell back to another model, and `-retryN` beside
    any of those when the harness died on the provider rather than on the diff.
    """
    found = []
    for directory in Path(round_dir).glob("reviewer*"):
        try:
            path = directory / hand_in.REPORT
            if not path.exists():
                path = directory / "final.md"
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue                    # no answer under it, or it went while we were looking
    return [path for _, path in sorted(found)]


def written_answer(out, text):
    """The file the answer just returned was read from.

    `call_retrying` gives every retry a directory of its own and returns only the text, so
    `out` itself holds a provider error whenever a retry is what finally answered -- naming it
    would hand the next fixer that error instead of the review.  Matched on the content, which
    is what makes the answer and the file the same thing.
    """
    out = Path(out)
    directories = sorted(turns.call_dirs(out),
                         key=lambda path: (path.stat().st_mtime_ns if path.exists() else 0, path.name),
                         reverse=True)
    for directory in directories:
        if turns.read_answer(directory / "final.md") == text:
            return directory / "final.md"
    for directory in directories:
        if (directory / hand_in.FILE).exists():
            return directory / "final.md"
    return out / "final.md"


def record_findings(lp, review_dir, submitted, verdict=None):
    """What the reviewer said, and where the whole of it is.

    Written together everywhere, because a `findings_file` left pointing at another answer
    would hand the next fixer the wrong review -- worse than the tail it replaces.
    """
    text = submitted.text(verdict)
    findings = submitted.findings
    sites = dict.fromkeys(
        f"{row['path']}:{row['line']}" for row in findings
        if "commit" in (proof := row["evidence"]) and "base" in proof
        and ("since" not in proof or row.get("replayed"))
        and hand_in.proof_failed(proof) and hand_in.proof_failed(proof["base"]))
    if sites:
        text += ("\n## For the fixer\n"
                 "ak saw a blocking proof fail on both the reviewed commit and base at "
                 f"{', '.join(sites)}. This alone cannot establish a regression. Base may include "
                 "changed tests. Check for a task requirement or concrete correctness risk. "
                 "Dispute any invented restriction with evidence.\n")
    source = review_dir / hand_in.REPORT
    review_dir.mkdir(parents=True, exist_ok=True)
    source.write_text(text)
    source.with_name(hand_in.FINDINGS_FILE).write_text(json.dumps(findings))
    lp.findings = text
    lp.state["findings"] = text.strip()[-8000:]
    lp.state["findings_file"] = str(source)
    lp.state["review_records"] = submitted.records


TARGET_RED = "target red on "


def target_red_record(commit, tests, *, excused_all=False):
    note = ("not held against this change" if excused_all else
            "the target fails these without this change; leave them alone")
    return "\n".join([f"{TARGET_RED}{commit}: {note}", *(f"  {test}" for test in tests)])


def overridden_section(state, *, with_log=False):
    """Why the loop failed what the reviewer passed, to lead wherever that review is shown.

    It lives in the round's review record, never in the reviewer's text, whose kept tail
    a long report would push it out of.  With `with_log`, the failing tests' output follows
    so a fixer reads every failure, not only the first line.
    """
    review = state.get("review")
    if not isinstance(review, dict):
        return ""
    why = review.get("overridden")
    log = review.get("overridden_log") if with_log else None
    text = turns.read_answer(log) if isinstance(log, str) and log else None
    excuse = ""
    if with_log and isinstance(tr := review.get("target_red"), dict) and tr.get("tests"):
        commit = f" on {tr['commit']}" if tr.get("commit") else ""
        excuse = (f"\n\nThe target itself fails {', '.join(tr['tests'])}{commit} "
                  "without this change: leave them alone.")
    if not why:
        return f"## Failing project tests{excuse}\n```\n{text.strip()}\n```\n\n" if text else ""
    if text and text.strip():
        return f"## Overridden to FAIL\n{why}{excuse}\n\n```\n{text.strip()}\n```\n\n"
    return f"## Overridden to FAIL\n{why}{excuse}\n\n"


def saved_findings(run_dir, state):
    """The last reviewer's whole text, for the fixer that has to work through it.

    `run.json` keeps a bounded tail of it, which is all a result page or a menu row needs;
    the round directory keeps the answer itself.  A resumed round must not be handed less than
    the round it continues would have been, so the file wins wherever it is still there --
    including for a run saved before the loop recorded which file that is, whose answers are
    still on disk: the tail was cut off the end of one of them, and that one is it.  Without
    a `run_dir` only the named file is read.
    """
    saved = state.get("findings") or ""
    tail = saved.strip()

    def candidates():
        if named := state.get("findings_file"):
            yield Path(named)
        if tail and run_dir is not None:
            for rnd in range(len(state.get("round_summaries") or []), 0, -1):
                yield from reversed(review_files(Path(run_dir) / f"round-{rnd}"))

    for path in candidates():
        if path.name == "final.md":
            # Older runs kept the tail of the worker's text-mode read.
            whole = turns.read_answer(path)
        else:
            # Reports keep proof output verbatim. Translating CR to LF can create a Notes heading.
            try:
                with path.open(errors="replace", newline="") as answer:
                    whole = answer.read()
            except OSError:
                continue
        if whole is not None and whole.strip().endswith(tail):
            return whole
    return saved


def without_followups(text):
    """The reviewer's answer as its fixer gets it, without follow-ups or unproven notes.

    Follow-ups do not hold this change up and start runs of their own once it merges; handed
    to a fixer told to address every finding below, they become out-of-scope work. Each section
    ends at the next heading of the same level or higher.
    """
    for pattern in (FOLLOWUPS, NOTES):
        heading = pattern.search(text or "")
        if heading:
            section = text[heading.end():]
            end = re.search(rf"^#{{1,{len(heading.group(1))}}}[ \t]", section, re.M)
            text = text[:heading.start()] + (section[end.start():] if end else "")
    return text


def record_flakes(state, text):
    """Keep each gate's flaky evidence with the current review, including checks after PASS."""
    for record in text.split("\n\n"):
        if record.startswith("flaky: ") and record not in state.get("followups", []):
            state.setdefault("followups", []).append(record)


def done_when_counts(dw_log, cmds):
    """(exited_zero, total) done-when commands, from the markers run_done_when writes.

    A marker only counts at the start of a blank-line-separated record, and only for the
    done-when command named on its `$ command` line.  Only `[exit 0]` is a pass: a signed
    status, `[killed at the limit]`, `[not run: the done-when limit was already spent]`
    and any marker text a later writer adds all count as failed, so nothing the loop
    reports ever vanishes from the reviewer's summary.  Whatever a command itself printed
    -- even a blank line plus a record-shaped `$ ...` / `[exit ...]` pair for a pending
    command -- never establishes provenance: when the records for one command disagree on
    the outcome, that command counts as failed.
    """
    marks = []
    for record in dw_log.split("\n\n"):
        match = re.match(r"\$ ([^\n]*)\n\[([^\]\n]*)\]", record)
        if match:
            marks.append((match.group(1), match.group(2) == "exit 0"))
    if cmds is None:
        return sum(ok for _, ok in marks), len(marks)
    hits = {}
    for cmd, ok in marks:
        hits.setdefault(cmd, []).append(ok)
    totals = {}
    for cmd in cmds:
        totals[cmd] = totals.get(cmd, 0) + 1
    passed = total = 0
    used = {}
    for cmd in cmds:
        outcomes, at = hits.get(cmd, []), used.get(cmd, 0)
        used[cmd] = at + 1
        if len(outcomes) == totals[cmd]:
            total += 1
            passed += outcomes[at]
        elif len(outcomes) > totals[cmd]:
            total += 1
            # printed records collide with the real one: fail closed, unless every
            # candidate agrees the command exited 0 -- then success is undisputed
            passed += all(outcomes)
        elif at < len(outcomes):
            total += 1  # a record went missing; trust the ones still there, in order
            passed += outcomes[at]
        # else: no record at all for this occurrence; nothing to count
    return passed, total


def failing_checks(dw_log):
    """Which done-when commands failed, and the last line each of them printed.

    What makes two failures the same failure: `run_done_when` writes one blank-line-separated
    record per command -- `$ <command>`, its marker, then its output -- and the last line is
    what the command finally said about itself.  Earlier lines carry run numbers, temporary
    paths and timings that differ every round, so comparing them would make every failure look
    new; the last line is the assertion or the exit message, which does not move unless
    something about the failure did.
    """
    found, failing = [], None
    for record in (dw_log or "").split("\n\n"):
        if record.startswith(("flaky: ", TARGET_RED)):
            continue
        match = re.match(r"\$ ([^\n]*)\n\[([^\]\n]*)\]", record)
        if match:
            # a marker counts only at the start of a record, as `done_when_counts` reads it;
            # a passing command's output is nobody's failure and a new record ends the last
            failing = None
            if match.group(2) != "exit 0":
                failing = [match.group(1), ""]
                found.append(failing)
            record = record[match.end():]
        if failing is None or LOOP_NOTE.match(record.lstrip()):
            continue    # the header, a passing command, or the loop talking about the gate
        # a blank line inside a command's own output split it into parts of its own: they are
        # all that command's, so the last line stays the last thing it said about itself
        printed = [line.strip() for line in record.splitlines() if line.strip()]
        if printed:
            failing[1] = printed[-1]
    return found


def first_failure(dw_log, command=None):
    """The first failing command and the line that says what failed: one line, for a person.

    With `command`, show its failure: the lander may have excused an earlier one.
    Not the line `failing_checks` compares on.  That last line is what stays still between
    rounds, and a suite ends on its tally -- `acceptance: FAILED (see ...)` -- which says that
    something failed and never what.  This is the first line the failing command started
    with FAIL, FAILED, ERROR or `not ok`, else the last line it printed, else the command
    alone; for one stopped at the limit, the loop's line saying what stopped it, less the
    command it repeats; a gate no command failed says what the loop said about it instead.
    Cut at 200 characters, the command gives way first: the log holds both whole.
    """
    failing, stopped, named, last, note = None, False, None, None, None
    records = (dw_log or "").split("\n\n")
    for record in records:
        if record.startswith(("flaky: ", TARGET_RED)):
            continue
        match = re.match(r"\$ ([^\n]*)\n\[([^\]\n]*)\]", record)
        if match:
            if failing is not None:
                break       # the next command's record: the first failing one said all it had
            if match.group(2) != "exit 0" and (command is None or match.group(1) == command):
                failing, stopped = match.group(1), match.group(2) == "killed at the limit"
            record = record[match.end():]
        for line in (line.strip() for line in record.splitlines()):
            if LOOP_NOTE.match(line):
                note = note or line
            elif failing is not None and line:
                named = named or (line if FAILURE_LINE.match(line) else None)
                last = line
    # A stop ends the list: `gate.run_done_when`'s line on it is the log's last record of its
    # kind, after all the stopped command printed, whatever that looked like.
    stop = next((record for record in map(str.strip, reversed(records))
                 if record.startswith("done-when: stopped after ")), "") if stopped else ""
    said = (stop.removeprefix("done-when: ").replace(f": {failing} (", " (", 1)
            .removesuffix(", and the commands after it, if any, were not run.")
            if stop else named or last or note or "")
    if failing:
        tail = f" \u2014 {said}" if said else ""
        room = max(40, 198 - len(tail))     # enough of the command to tell which it is
        shown = failing if len(failing) <= room else failing[:room - 1] + "\u2026"
        said = f"`{shown}`{tail}"
    return said if len(said) <= 200 else said[:199] + "\u2026"


def changed_paths(lp, head, *only, since=None):
    """Every path the branch changes from its base to `head`, removed ones included, `only`
    narrowing git's diff (`--diff-filter=D`); with `since`, every path that commit has otherwise.
    Each name byte for byte (`git_bytes`): every list of them spells a name alike, and handed
    back to git it is still the file it names."""
    return [p for p in gitcall.git_bytes(lp.wt, "diff", "--name-only", "-z", "--no-renames", *only,
                                         *([since, head] if since else [f"{lp.base_sha}...{head}"]),
                                         "--").split("\0") if p]


def changed_test_paths(lp, head="HEAD", named=True, changed=None):
    """The branch's changed tests among `changed`, by default `changed_paths(lp, head)`:
    test-shaped paths, and with `named` every file a done-when command names."""
    # Include removed paths too: renaming a test out of discovery must remain visible.
    return [p for p in (changed_paths(lp, head) if changed is None else changed) if (
        any(part in TEST_DIRS for part in Path(p).parts[:-1]) or test_named(p)
        or (named and any(p in cmd for cmd in getattr(lp, "cmds", []))))]


def tests_between(lp, since, head, named=True):
    """The tests `head` has otherwise than `since`, one the last fix restored to base's among them. A
    test split into a folder, or joined again, is still that test: its `test_runner/driver.py` is
    named like none, so what the branch's own diff and this one call a test counts with all below it."""
    changed = changed_paths(lp, head, since=since)
    tests = {*changed_test_paths(lp, head, named), *changed_test_paths(lp, named=named, changed=changed)}
    return [p for p in changed if not tests.isdisjoint((p, *map(str, Path(p).parents)))]


def test_named(path):
    return Path(path).name.startswith("test_") or any(Path(path).match(shape)
                                                       for shape in TEST_NAMES)


# Where tests live and what they are called, in the common languages' own conventions:
# Python's tests/ and test_*.py, Go's *_test.go, Ruby's spec/ and *_spec.rb, JavaScript's
# __tests__/, *.test.js and *.spec.js, CartTest and CartTests in the languages of classes.
TEST_DIRS = ("tests", "test", "spec", "specs", "__tests__")


TEST_NAMES = ("*_test.*", "*_spec.*", "*.test.*", "*.spec.*",
              *(f"*{name}.{kind}" for name in ("Test", "Tests")
                for kind in ("java", "kt", "php", "cs", "swift")))


def hunks(lp, path, since, head, was=None):
    """The hunks of `path` from the commit `since` to `head`, no context, as git reads a
    conflict: (old start, old count, new start, new count) each, in order.  Two commits'
    trees, not their merge base's: after a rebased push the coordinates are the reviewed
    commit's own, and the base is already the merge base.  `was` names where a renamed or
    copied `path` was on `since`: the diff is then of those two files."""
    sides = (f"{since}:{was}", f"{head}:{path}") if was else (since, head, "--", f":(literal){path}")
    diff = gitcall.git(lp.wt, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
               "--unified=0", *sides, env=gitcall.EXACT_PATHS)
    return [(int(hunk[1]), int(hunk[2] or 1), int(hunk[3]), int(hunk[4] or 1))
            for hunk in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", diff, re.M)]


def in_hunks(line, found):
    """Whether `line` is inside those hunks' new side.  A pure removal leaves an anchor
    between the two surviving neighbouring lines."""
    return any(start <= line < start + count if count else line in (start, start + 1)
               for _, _, start, count in found)


def changed_line(lp, row, head, since=None):
    """Whether the finding's line is inside the diff to `head` from `since`: the base, or the
    commit the last review judged, for a later round."""
    return in_hunks(row["line"], hunks(lp, row["path"], since or lp.base_sha, head))


def inside_fix(lp, row, since, head):
    """A `findings` row's `inside_fix`: 1 where its line is one the fix wrote from `since`, the
    commit the last review judged, to `head` (the new side of git's diff between them, renames
    and copies followed: a pure removal writes none), else 0; None with no `since` or line, or
    where git cannot read that diff."""
    if since is None or row.get("line") is None:
        return None
    try:
        # -z and every byte kept: each path as it is, never quoted, and handed back to git a
        # source name that is not UTF-8 still names its file
        named = iter(gitcall.git_bytes(lp.wt, "diff", "-M", "-z", "--name-status", since,
                                       head, "--").split("\0"))
        for status, path in zip(named, named):
            # a rename or a copy names its source first
            path, was = (next(named), path) if status[0] in "RC" else (path, None)
            if path == row["path"] and status != "D":
                return int(any(start <= row["line"] < start + count
                               for _, _, start, count in hunks(lp, path, since, head, was)))
        return 0
    except config.Error:
        return None


def capped(lp, diff):
    """A diff cut at DIFF_CAP, saying where the rest is."""
    if len(diff) > DIFF_CAP:
        return diff[:DIFF_CAP] + f"\n\n[diff truncated at {DIFF_CAP} bytes; use git in {lp.wt} for the rest]"
    return diff


def at_commit(commit, source=None, paths=()):
    """Put a throwaway checkout (`worker.boxed`'s `first`) at `commit` with `paths` from `source`.
    A local edit is no part of a commit, nor is one an index flag hides."""
    from . import box
    # sync_subs moves the submodules that are here; the user's setting would reach for missing ones.
    git = shlex.quote(box._ours("git") or "git") + " -c submodule.recurse=false"
    lines = ["set -eo pipefail",
             "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR " + shlex.join(gitcall.EXACT_PATHS),
             "clean() {", "  local d=$1",
             f'  test -z "$({git} -C "$d" ls-files -u)" || {git} -C "$d" reset --quiet --mixed HEAD',
             *(f'  {git} -C "$d" ls-files -z | {git} -C "$d" update-index -z {flag} --stdin'
               for flag in ("--no-assume-unchanged", "--no-skip-worktree")), "}",
             "sync_subs() {", "  local d=$1 line sha sub",
             '  while IFS= read -r -d "" line; do',
             '    [[ $line == "160000 "* ]] || continue',
             '    read -r _ sha _ <<< "${line%%$\'\\t\'*}"',
             '    sub="$d/${line#*$\'\\t\'}"',
             '    if test -e "$sub/.git"; then',
             '      clean "$sub"',
             f'      {git} -C "$sub" checkout --quiet --force --detach "$sha" --',
             '      sync_subs "$sub"', "    fi",
             f'  done < <({git} -C "$d" ls-files -s -z)', "}",
             "clean .",
             f"{git} " + shlex.join(["checkout", "--quiet", "--force", "--detach", commit, "--"])]
    # A file in a folder's place takes what the folder held along: git finds no match for those names then.
    laid = {*paths}
    paths = [p for p in paths if laid.isdisjoint(map(str, Path(p).parents))]
    if paths:
        # Git's C-quoted lines are pure ASCII for any raw path bytes (newlines, non-UTF-8).
        esc = {34: '\\"', 92: '\\\\', 10: '\\n', 13: '\\r', 9: '\\t'}
        quoted = "\n".join('"' + "".join(esc.get(b, chr(b) if 32 <= b <= 126 else f"\\{b:03o}")
                                         for b in b":(literal)" + os.fsencode(p)) + '"' for p in paths)
        lines.append(f"{git} " + shlex.join(["restore", f"--source={source}", "--staged", "--worktree",
                                             "--pathspec-from-file=-"]) + f" <<'__AK_PATHS__'\n{quoted}\n__AK_PATHS__")
    lines.append("sync_subs .")
    return "\n".join(lines)


def proof_on(lp, command, log_path, revision=None, tests_from=None, env=None, cited=None, laid=None):
    """Replay evidence at `revision` with the changed tests of `tests_from` laid over, in a throwaway
    copy of the run's checkout, leaving the round's `replay` row in history. `env` changes the
    command's environment, None dropping a variable. `cited` asks whether that exact path was
    among those laid over, `laid` in place of all changed tests."""
    # The owner, 23 Dec 2026, in place of their 18 Nov "this stays as it is" about the clean-up
    # after a proof: it runs in a copy that goes with it, so there is nothing to undo.
    from . import gate  # here, not at the top: gate reaches run
    asked = time.time()
    run_record.stop_check(lp.run_dir)
    if laid is None:
        laid = tests_between(lp, revision, tests_from) if tests_from and not lp.scratch else []
    first = None if lp.scratch else at_commit(revision, tests_from, laid)
    lp.log(f"--- review proof: checking {revision or 'workspace'}")
    env = {key: value for key, value in {**gate.suite_env(), **(env or {})}.items()
           if value is not None and key not in (hand_in.ENV, hand_in.CONTINUE)}
    try:
        with run_record.scratch(lp.run_dir) as cache, log_path.open("w+b") as progress:
            # Same-size revisions can share a timestamp, making ignored bytecode look valid.
            env["PYTHONPYCACHEPREFIX"] = cache
            progress.write(f"$ {command} (on {revision or 'workspace'})\n".encode())
            progress.flush()
            start = progress.tell()
            with history.check((lp.run_dir, lp.rnd, "replay", revision), command, asked) as ended:
                try:
                    code, _, killed = worker.boxed(
                        ["bash", "-c", command], lp.done_when_limit, silence=lp.turn_limit,
                        activity=log_path, output=progress, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL, cwd=str(lp.wt), env=env, used=ended, first=first)
                except (FileNotFoundError, PermissionError) as exc:
                    code, killed = (127 if isinstance(exc, FileNotFoundError) else 126), False
                    progress.write(str(exc).encode())
                ended["exit"] = None if killed else code
            output = hand_in.output_excerpt(progress, start)
            progress.write(f"\n[{'did not finish' if killed or code < 0 else f'exit {code}'}]\n".encode())
        turns.memory_cap_note(lp.run_dir, lp.log)
        return {"returncode": code, "output": output, "killed": killed,
                **({"tests": tests_from} if tests_from else {}),
                **({} if cited is None else {"cited_path_restored": cited in laid})}
    finally:
        worker.kill_marked(gitcall.run_child_env().get(worker.RUN_MARKER), log=lp.log, exact=True)


def _proof_before(lp, command, log_path, revision, head, cited=None, proof=None, again=None):
    named, tests = tests_between(lp, revision, head), {*tests_between(lp, revision, head, named=False)}
    # a folder on one side and a file on the other are one place
    own = [f"{path}/" for path in changed_paths(lp, head, "--diff-filter=a", since=revision)]
    new = {path for path in named
           if not any(f"{path}/".startswith(had) or had.startswith(f"{path}/") for had in own)}
    here = [proof, *([again] if again else ())] if proof else ()
    proofs, started = [], []
    for laid in dict.fromkeys(tuple(path for path in named if path in each)
                              for each in (new & tests, new, new | tests, {*named})):
        if started and not new.issuperset(laid):
            break
        ran = proof_on(lp, command, log_path.with_stem(f"{log_path.stem}{len(proofs) or ''}"),
                       revision, head, cited=cited, laid=laid)
        proofs.append((ran, laid))
        if ran["returncode"] == 0 and not ran["killed"]:
            # Laying a new check-named file over `revision` can pass by chance while `revision`'s
            # own run already showed the same fault with another time: ask that run again first.
            if here and len(proofs) > 1:
                same = old_fault(lp, command, here, log_path, revision, head, proofs[:-1])
                if same is not None:
                    return same, True
            return ran, False
        if here and len(proofs) == 1 and told_apart(here, [ran]) == []:
            return ran, True
        if ran["returncode"] not in (126, 127):
            started.append(ran)
    return next(filter(hand_in.proof_failed, reversed(started)), started[0] if started else proofs[0][0]), proofs


def proof_before(lp, command, log_path, revision, head, cited=None, proof=None, again=None):
    """`proof_on` the code at `revision`, before the change or its last fix: only what fails there is an
    older fault.  It keeps its own files, as one named like a test or by a check may be the very product
    that broke, and the tests it has not are laid over: failing as `proof` and `again` do it has that
    fault.  Else the other new files a check names are laid over too, and a pass decides unless the first
    run already showed that fault (`old_fault`, 15 findings in 8 of 445 runs were weighed wrongly, Dec 2026),
    else the last that failed, else the first that started.
    Only where none could start are files of its own replaced or removed as well, first tests, then all a
    check names: a mix of both versions says nothing of `revision`."""
    return _proof_before(lp, command, log_path, revision, head, cited=cited, proof=proof, again=again)[0]


def told_apart(here, there):
    """The words by which an older revision's runs, `there`, show another fault than the change's, `here`:
    none where they show the same, and None where they end with another exit code or print another number
    of words.  A word that two runs of one version print differently counts for nothing: a time, say, or a
    temporary path."""
    words = len(here[0].get("output", "").split())
    mine, old = ([said for each in runs if hand_in.fails_as(each, here[0])
                  and len(said := each.get("output", "").split()) == words] for runs in (here, there))
    if not hand_in.proof_failed(here[0]) or len(old) < len(there):
        return None
    return [now[0] for now, then in zip(zip(*mine), zip(*old))
            if len({*now}) == len({*then}) == 1 and now[0] != then[0]]


def old_fault(lp, command, here, log_path, revision, head, tried):
    """Whether `revision` shows the fault `here` shows at `head` in any run of `tried`, returning that
    layout's first run, else None.  Of 139 findings off the change's lines whose command failed on base
    too from 15 Dec 2026 to 2 Jan 2027, 83 are older faults by this.
    The time a quick test took often comes out the same in both runs here and not in the one there, 1 in 4
    at worst.  So words that tell the versions apart are asked for again: after five times it is 1 in 4,096.
    Each layout `_proof_before` ran on `revision` whose failure only words tell apart is asked again on its own."""
    here = list(here)
    runs = [(index, [ran], laid) for index, (ran, laid) in enumerate(tried)]
    for step in range(6):
        still = []
        for index, there, laid in runs:
            apart = told_apart(here, there)
            if apart == []:
                return there[0]
            if apart:
                still.append((index, there, laid))
        if not still or step == 5:
            return None
        log = log_path.with_stem(f"{log_path.stem}-again{step + 1}")
        here.append(proof_on(lp, command, log.with_stem(f"{log.stem}-commit"), head))
        for index, there, laid in still:
            old_log = log.with_stem(f"{log.stem}-before{index or ''}")
            there.append(proof_on(lp, command, old_log, revision, head, laid=laid))
        runs = still
    return None


def before_at_base(lp, row):
    before = row.get("before", "").strip()
    if not before:
        return False
    named = re.match(r"(?:base\s+)?([^\s:]+)(?::|\s|$)", before)
    if named:
        commit = gitcall.git(lp.wt, "rev-parse", "--verify", "--end-of-options",
                     f"{named[1]}^{{commit}}", check=False)
        if commit and gitcall.git_out(lp.wt, "merge-base", "--is-ancestor", commit, lp.base_sha)[0] == 0:
            return True
    code, content = gitcall.git_out(lp.wt, "show", f"{lp.base_sha}:{row['path']}")
    return code == 0 and before in content


def earlier_findings(state):
    """The blocking findings the last review handed in, as weighed then: the copy this review
    took when it started (`review_pending`), which no dying attempt overwrites, else the records."""
    pending = state.get("review_pending")
    if isinstance(pending, dict) and isinstance(pending.get("earlier"), list):
        return [row for row in pending["earlier"] if isinstance(row, dict)]
    return [row for row in (state.get("review_records") or [])
            if isinstance(row, dict) and row.get("kind") == "finding"]


def asked_by(run_dir):
    """What the task saved there asks for (`taskfile.asked`), its title and blank lines aside, as a retry's
    may say only that it is one or add `## Decided`.  None where it cannot be read."""
    try:
        return [line for line in taskfile.asked(taskfile.parse_task(run_dir / "task.md")[1])
                if line.strip() and line[:2] != "# "]
    except (OSError, ValueError, config.Error):
        return None


def inherited_findings(lp):
    """What the last review of this change in another attempt proved and blocked on, each marked by this
    run's own task (`cite`): none where it passed, and none for a scratch run.  What was left before it that
    review had answered.  The last is that of a commit this run goes on from, where there is one: a task can
    go on from an older attempt's branch.  Read once and kept with the run, as its task is: whoever goes on
    with its first turns gets the same.  With it come who reviewed, what that review turned down, while this
    task asks the same, and the attempts whose proofs a dispute shows (`earlier_proofs`)."""
    kept = [] if lp.scratch else lp.state.get("inherited")
    if kept is not None:
        return kept
    others = sorted(transitions.runs_on(pr=lp.state.get("review_pr") or lp.state.get("pr"),
                                        change=transitions.change_of(lp.state), exclude=lp.run_dir),
                    key=lambda state: state.get("started_at") or 0, reverse=True)
    last = max((state for state in others if state.get("reviewed_sha")), default={}, key=lambda state: gitcall.git_out(
        lp.wt, "merge-base", "--is-ancestor", state["reviewed_sha"], "HEAD")[0] == 0)
    # A run stopped, blocked or re-entering landing after a passing review overwrites `verdict`: its last
    # review still left neither `findings_by` nor open findings, or named PASS on `review`.
    if (last.get("verdict") == "PASS"
            or (last.get("review") or {}).get("verdict") == "PASS"
            or not last.get("findings_by") and not earlier_findings(last)):
        last = {}
    # what was proved there is asked again here; how that attempt weighed it stays there, and so does an
    # earlier commit's pass (`since`) where ak ran the proof again: not on that one, and tests may have changed
    asked = "kind", "path", "line", "what", "why", "requirement"
    lp.state["inherited"] = cite(lp, [
        {**{key: row[key] for key in asked if key in row},
         "evidence": {key: value for key, value in row["evidence"].items()
                      if key != "since" or not row.get("replayed")}}
        for row in earlier_findings(last) if "run" in row["evidence"]])
    lp.state["attempts"] = [state["run_id"] for state in reversed(others)]
    if "findings_by" in last:
        lp.state["findings_by"] = last["findings_by"]
    if last.get("turned_down") and (asks := asked_by(lp.run_dir)) and asks == asked_by(config.RUNS / last["run_id"]):
        lp.state["turned_down"] = last["turned_down"]
    lp.save()
    return lp.state["inherited"]


def inherited_section(rows, tried=(), handed=()):
    """The builder gets each proof as that attempt read it, base's run too, as a fixer does. The reviewer
    gets each replay at its answer site.
    Of 31 that relaunched tasks inherited 9 still failed in what merged (Dec 2026)."""
    if not rows:
        return ""
    lines = ["\n\n## What earlier attempts at this change were sent back for"]
    if not tried:
        for site, row in hand_in.numbered(rows):
            lines.append("- " + hand_in.item_text(row, site).replace("\n", "\n  "))
        lines.append("Mend each that still holds, unless this task drops it. Dispute a finding that is wrong "
                     f"or that the task drops with `{command_help.HAND_IN_DISPUTE}`. A command must exit 0.")
        return "\n".join(lines)
    # Only findings left to the reviewer get an answer number.
    sites = {id(target["finding"]["evidence"]): site for site, target in hand_in.numbered(handed)}
    for row, now, failing in tried:
        site = sites.get(id(now), f"{row['path']}:{row['line']}")
        result = replay_word(row, now, failing).removesuffix("; kept as a note")
        lines.append(f"- {site} - {row['what']} - {row['why']}\n  proof: {now['run']} - {result}")
    lines.append("Each that still fails is left to you below: uphold it unless this task dropped it "
                 "or it is no defect. Of the others hand in what still holds, where it stands now.")
    return "\n".join(lines)


def dispute_rows(lp):
    """The disputes the round's builder or fixer handed in, each once."""
    rows = []
    for file in lp.state.get("dispute_files", []):
        submitted = hand_in.read(file)
        for row in submitted.disputes if submitted is not None else ():
            if row not in rows:
                rows.append(row)
    return rows


def moved_lines(lp, path, line, since, head):
    """(the lines on `head` where line `line` of `path` at `since` can sit, whether the diff
    between them touched the line): one line where a fix above it moved a line it never
    touched; the lines the fix put in its place where it rewrote it; the removal's anchor,
    the line before it, where it deleted it; the line itself where there is no delta."""
    shift = 0
    for start, old, now, new in hunks(lp, path, since, head) if since else ():
        if old == 0:
            start += 1      # lines were added after `start`: what follows it moves
        if line < start:
            break
        if line < start + old:
            return (range(now, now + new) if new else range(max(now, 1), max(now, 1) + 1)), True
        shift += new - old
    return range(line + shift, line + shift + 1), False


def placed(lp, row, since, head):
    """Where an earlier finding stands on `head`: (its line there, whether the fix delta since
    `since` touched the line, every line it may stand at: its own, or those the fix put in its
    place).  A line the fix left alone moved with it; one the fix rewrote stands at the line
    the fix put in its place that reads most like it (a tie goes to the first); one the fix
    deleted stands at the removal's anchor.  The site a finding is listed and handed at,
    whatever the fix did to its line."""
    lines, touched = moved_lines(lp, row["path"], row["line"], since, head)
    line = lines[0]
    if len(lines) > 1:
        was = line_of(lp, since, row["path"], row["line"])
        now = gitcall.git(lp.wt, "show", f"{head}:{row['path']}", check=False).splitlines()
        line = max(lines, key=lambda at: (difflib.SequenceMatcher(
            None, was, now[at - 1] if at <= len(now) else "").ratio(), -at))
    return line, touched, lines


def line_of(lp, commit, path, line):
    """The text of that line of `path` at `commit`, '' where there is none."""
    text = gitcall.git(lp.wt, "show", f"{commit}:{path}", check=False).splitlines()
    return text[line - 1] if 0 < line <= len(text) else ""


def earlier_sites(lp, head, since):
    """Sites of earlier blocking findings, still in scope wherever the fix moved them."""
    return {(row["path"], at) for row in earlier_findings(lp.state)
            for at in moved_lines(lp, row["path"], row["line"], since, head)[0]}


def replay_findings(lp, rows, head, start=1):
    """Each earlier `--run` finding proven again on `head`: (the row, its evidence now, whether
    it blocks).  A proof failing as it was proven (`hand_in.fails_as`) blocks whatever the
    reviewer hands in; one that cannot run or finish is a note, as in the first round, and so
    is one failing otherwise, while a hang proven with 124 still blocks as it hangs."""
    replayed = []
    if rows:
        lp.round_dir.mkdir(parents=True, exist_ok=True)   # the replay logs come before the turn
    for index, row in enumerate(rows, start):
        command = row["evidence"]["run"]
        now = {"run": command, "commit": head or "workspace",
               **proof_on(lp, command, lp.round_dir / f"replay-{index}.log", head)}
        replayed.append((row, now, hand_in.fails_as(now, row["evidence"])))
    return replayed


def replay_word(row, now, failing):
    """How `row`'s replayed proof went, for the reviewer and the record."""
    code = now["returncode"]
    if now.get("killed") or code < 0:
        return "did not finish; kept as a note"
    if code in (126, 127):
        return f"could not run (exit {code}); kept as a note"
    if failing:
        return f"still fails (exit {code})"
    if code:
        proven = row["evidence"]["returncode"]
        return f"fails with exit {code}, not the exit {proven} it was proven with; kept as a note"
    return "fixed (the proof passes now)"


def replay_section(replayed, since):
    """What the reviewer is told of ak's replay of earlier findings on this commit."""
    lines = [f"- {row['path']}:{row['line']} - {row['what']} - {replay_word(row, now, failing)}"
             for row, now, failing in replayed]
    return (f"## Earlier findings, re-proven by ak on this commit\n"
            + ("\n".join(lines) if lines else "(none)")
            + "\nA proof still failing as proven blocks. A passing proof is a note. "
            + (f"A new finding blocks only on the line of an earlier blocking finding, inside the "
               f"fix delta since {since[:12]}, citing what the task asks for, or with a proof that "
               "passes on base, or on that commit where no newer base came in since: the change broke "
               "it. Any other is a follow-up." if since else
               "A new finding blocks wherever it is in the change."))


def only_added_to(lp, since, head):
    """Whether `head` is `since` with plain commits of its own on top: no merge, rebase or
    fast-forward brought newer main in."""
    return (all(gitcall.git_out(lp.wt, "merge-base", "--is-ancestor", *pair)[0] == 0
                for pair in ((lp.base_sha, since), (since, head)))
            and gitcall.git_out(lp.wt, "rev-list", "--merges", f"{since}..{head}") == (0, ""))


def weigh_review(lp, submitted, head=None, since=None, replayed=()):
    """The reviewer's editable copy cannot decide what blocks the reviewed commit.

    In a later round (`since` names the commit the last review judged) a new finding blocks
    only inside the fix delta, or with a proof that passes on `since` or on base, and is a
    follow-up elsewhere. Earlier sites remain in scope. ak's own replay of earlier findings
    (`replayed`) is weighed with the reviewer's, each where the fix left its line (`placed`): one
    still failing as proven blocks whether or not the reviewer handed it in again; one fixed,
    failing otherwise or unable to run is a note.
    What fails alike on base (`old_fault`) is an older defect, a follow-up off the change's
    lines, unless it passes on `since`: it broke again.  What the task asks for (`cite`)
    blocks in every round though base lacks it too: 7 merges lacked work a review had proven
    missing so (18 to 27 Dec 2026).
    A finding handed in with a quote is a note, in every round and at every line.  A record
    whose kind this changes keeps the one handed in as `handed`.  Each record citing the task
    is marked as its own words stand there (`cite`)."""
    if not any(row["kind"] in ("finding", "follow-up") for row in submitted.records) and not replayed:
        return submitted
    head = None if lp.scratch else head or gitcall.git(lp.wt, "rev-parse", "HEAD")
    earlier = earlier_sites(lp, head, since)
    # newer main that came in since that review may have brought what fails now, here or on base
    same_main = not since or only_added_to(lp, since, head)
    records = []
    for index, row in enumerate(cite(lp, submitted.records), 1):
        if row["kind"] not in ("finding", "follow-up"):
            records.append(row)
            continue
        evidence = row["evidence"]
        kind = was = row["kind"]
        asked, failing = "requirement" in row and row["asked"], False
        # Without --before, prove it on both commits: passing on base and failing here
        # shows the change caused it, wherever the reviewer placed its site.
        deferred = kind == "follow-up" and "before" not in row
        if kind == "follow-up":
            if not lp.scratch and "run" in evidence:
                command = evidence["run"]
                here = {"run": command, "commit": head, **proof_on(
                    lp, command, lp.round_dir / f"proof-{index}-commit.log", head)} if deferred else evidence
                base = proof_before(lp, command, lp.round_dir / f"proof-{index}-base.log", lp.base_sha, head,
                                    cited=row["path"], proof=here, again=evidence)
                evidence = {"run": command, "commit": lp.base_sha, **base}
                if deferred:
                    evidence = {**here, "base": {"sha": lp.base_sha, **base}}
                    failing = hand_in.fails_as(evidence, row["evidence"])
                    if failing and base["returncode"] == 0 and not base["killed"]:
                        kind = "finding"
                    deferred = not (failing and hand_in.proof_failed(base))
        elif "quote" in evidence:
            # a quote shows where to look; only a failing command decides what must be fixed
            kind = "note"
        else:
            command = evidence["run"]
            evidence = {"run": command, "commit": head or "workspace",
                        **proof_on(lp, command, lp.round_dir / f"proof-{index}-commit.log", head)}
            tried = None
            if not lp.scratch:
                base, tried = _proof_before(
                    lp, command, lp.round_dir / f"proof-{index}-base.log", lp.base_sha, head,
                    cited=row["path"], proof=evidence, again=row["evidence"])
                evidence["base"] = {"sha": lp.base_sha, **base}
            failing = hand_in.fails_as(evidence, row["evidence"])
            if not failing:
                kind = "note"
            elif not lp.scratch and not asked and not changed_line(lp, row, head):
                base = evidence["base"]
                same = (base if tried is True else None if tried is False else
                        old_fault(lp, command, [evidence, row["evidence"]],
                                  lp.round_dir / f"proof-{index}.log", lp.base_sha, head, tried))
                if same is not None:
                    evidence["base"] = {"sha": lp.base_sha, **same}
                    kind = "follow-up"
                elif not hand_in.proof_failed(base) and (base["returncode"] != 0 or base["killed"]):
                    kind = "note"
        # a defect from before the task is a follow-up above, whichever round finds it: only
        # what would still block is held to the fix delta, and a proof passing on base or on the
        # commit the last review judged shows what the change or its fix broke, wherever it is
        on_base = evidence.get("base")
        broke = on_base and on_base["returncode"] == 0 and not on_base["killed"]
        outside = (kind == "finding" and since and not broke and not asked
                   and (row["path"], row["line"]) not in earlier
                   and not changed_line(lp, row, head, since))
        older = was == "finding" and failing and kind != "finding"
        if since not in (None, head) and same_main and (outside or older):
            # a proof that cannot run or finish there shows no break, as on base above
            on_since = proof_before(lp, evidence["run"], lp.round_dir / f"proof-{index}-since.log",
                                    since, head, proof=evidence, again=row["evidence"])
            if on_since["returncode"] == 0 and not on_since["killed"]:
                kind, outside, evidence["since"] = "finding", False, since
        if outside:
            # too late to hold the change up, yet proven: a fix run of its own mends it once merged
            # (`handback.start_followups`).  As a note it was lost, 5 times in 6,055 runs (Dec 2026)
            kind, deferred, failing = "follow-up", True, True
        row = {**row, "kind": kind, "evidence": evidence}
        if outside:
            row["outside"] = f"the fix delta since {since[:12]}; judged in an earlier round"
            lp.log(f"Kept as a follow-up {row['path']}:{row['line']}: outside the fix delta")
        if kind == "follow-up":
            if "before" not in row and not deferred:
                row["before"] = f"base {lp.base_sha}: the proof fails there too"
            reason = ("no base commit" if lp.scratch else
                      "needs a --run proof" + ("" if deferred else " that fails on base")
                      if "run" not in evidence else
                      ("the command did not fail on this commit as it was proven" if deferred
                       else "the command did not fail on base") if not (
                          failing if deferred else hand_in.proof_failed(evidence.get("base", evidence))) else
                      "--before names no commit in base's history or quote present at base"
                      if not deferred and not before_at_base(lp, row) else "")
            if reason:
                row.update(kind="note", dropped=reason)
                lp.log(f"Dropped follow-up {row['path']}:{row['line']}: {reason}")
        records.append(row if row["kind"] == was else {**row, "handed": was})
    if replayed:
        handed = [row for row in records if isinstance(row.get("evidence"), dict)]
        extra = []
        for index, (row, now, failing) in enumerate(replayed, 1):
            # where the fix left its line, whatever base has there: git's diff tells neither a
            # moved line nor one the change added from one it put back as base has it
            line, touched, sites = placed(lp, row, since, head)
            row = {**row, "line": line, "finding_id": history.finding_id(row)}
            if not failing:
                extra.append({**row, "handed": row["kind"], "kind": "note", "evidence": now,
                              "replayed": "fixed; its proof passes now"
                              if now["returncode"] == 0 and not now.get("killed")
                              else replay_word(row, now, failing)})
                continue
            # Count a blocking proof the reviewer also submitted at this site only once.
            if any(each["evidence"].get("run") == now["run"] and each["kind"] == "finding"
                   and each["path"] == row["path"] and each["line"] in sites for each in handed):
                continue
            # the next fixer weighs it against base as the first one did, wherever main stands by now; its
            # earlier run may be of another commit: what that printed otherwise can be the fix's doing
            base = {} if lp.scratch else {"base": {"sha": lp.base_sha, **proof_before(
                lp, now["run"], lp.round_dir / f"replay-{index}-base.log", lp.base_sha, head,
                cited=row["path"], proof=now, again=now)}}
            extra.append({**row, "kind": "finding", "evidence": {**row["evidence"], **now, **base}, "replayed": (
                "still failing; it blocks until its proof passes"
                + ("; the fix changed its line" if touched else ""))})
            lp.log(f"Earlier finding {row['path']}:{row['line']} still fails on this commit")
        closing = records.pop() if records and records[-1]["kind"] in hand_in.CLOSING else None
        records.extend(cite(lp, extra))
        if closing is not None:
            records.append(closing)
    return hand_in.Review(records)


def cite(lp, records):
    """Each record's `requirement` marked `cited`: present only where those exact characters
    stand on one line of the task the loop saved, whatever that file's line endings, and never
    in the reviewer's checkout, which the reviewer can write.  The mark confirms wording alone,
    and a record is marked by its own words, whatever an earlier record of its finding cited.
    `asked` where such a line stands outside the task's `## Decided`, which asks for nothing."""
    if not any("requirement" in row for row in records):
        return records
    try:
        body = taskfile.parse_task(lp.run_dir / "task.md")[1]
        absent = "no line of the task holds these exact characters"
    except (OSError, ValueError, config.Error):
        body, absent = "", "ak could not read the task"

    def held(words, lines):
        return bool(words.strip()) and any(words in line for line in lines)
    return [{**row, "cited": "present" if held(row["requirement"], body.splitlines()) else absent,
             "asked": held(row["requirement"], taskfile.asked(body))} if "requirement" in row else row
            for row in records]


def review_disputes(lp, head):
    """Keep the finding snapshot the fixer received; replay its dispute on the reviewed work."""
    disputes = []
    for index, row in enumerate(dispute_rows(lp), 1):
        evidence = row["evidence"]
        if "run" in evidence:
            command = evidence["run"]
            evidence = {"run": command, "commit": head or "workspace", **proof_on(
                lp, command, lp.round_dir / f"dispute-{index}.log", head)}
        disputes.append({**row, "evidence": evidence})
    return hand_in.Review(disputes)


def dispute_section(disputes, handed, by):
    """Every proof names the same answer site as its finding, wherever the fix moved it."""
    lines = ["## Earlier findings left to you"]
    for site, target in hand_in.numbered(handed):
        answered = [row for row in disputes.disputes if row["finding"] == target["finding"]]
        lines.append(f"- {site} - {target['what']} - " + (f"disputed by the {by}" if answered else
                     "an earlier attempt at this change was sent back for it, and its proof still fails"))
        for row in answered:
            row["answer_site"] = site
    return "\n".join([*lines, command_help.ANSWER_DISPUTES, "", disputes.text()])


def earlier_proofs(lp, disputes):
    """What each earlier review of this change proved with the command of a finding now disputed: the finding
    keeps only the newest run (`weigh_review`).  Each stands with its own site and words, as one command
    can prove several findings.  Only a weighed proof names its `commit`: a reviewer that stopped without
    a verdict leaves what its own editable checkout printed, which proves nothing."""
    now = [row["finding"]["evidence"] for row in disputes.disputes]
    commands = {evidence["run"] for evidence in now if "run" in evidence}
    if not commands:
        return ""
    runs = [*(config.RUNS / name for name in lp.state.get("attempts", ())), lp.run_dir]
    files = [file for run in runs
             for file in sorted(run.glob(f"round-*/*/{hand_in.FINDINGS_FILE}"),
                                key=lambda file: file.stat().st_mtime_ns)]
    rows = [row for file in files for row in json.loads(file.read_text())
            if row["evidence"].get("run") in commands and "commit" in row["evidence"]
            and row["evidence"] not in now and not row.get("replayed")]
    return "".join(["\n\n## What earlier reviews proved with a disputed finding's command" if rows else "",
                    *("\n- " + hand_in.item_text(row).replace("\n", "\n  ") for row in rows)])


def failing_blocks(text, where, cap=None):
    """What a fixer reads of a failed check: its last `cap` characters, as before, and ahead of
    them every block that begins above that end and says what failed.

    A suite run in pieces prints each piece's failures where that piece ends, so the end alone
    can hold none of a red piece printed earlier: a landing fixer handed the last 20 KB never
    saw the red file 32 KB before it.  A block is a line that names a failure
    (`FAILURE_LINE`, at the start of the line) and the indented lines under it, taken whole
    even where the end begins inside it.  The end is kept whole too, so nothing the end alone
    showed is ever traded for a block, and the whole is saved under `where` and named first.
    """
    cap = turns.OUT_CAP if cap is None else cap
    if len(text) <= cap:
        return text
    above, blocks, block, at = len(text) - cap, [], None, 0
    for line in text.splitlines(keepends=True):
        began, at = at, at + len(line)
        line = line.rstrip("\r\n")
        if FAILURE_LINE.match(line):
            if began >= above:
                break       # this block and every later one lie whole in the end
            block = [line]
            blocks.append(block)
        elif block is not None and (not line or line[:1].isspace()):
            block.append(line)
        elif began >= above:
            break
        else:
            block = None
    named = "\n".join("\n".join(block).rstrip() for block in blocks)
    shown = f"{named}\n\n... the end of the output:\n{text[-cap:]}" if named else text[-cap:]
    return f"{turns.kept(io.BytesIO(text.encode()), where, 'failed-check')}\n{shown}"


def excused(failure):
    """What a landing fixer is told of the target's own red its check ran over (`land.red_part`)."""
    return "".join(f"\n\nThe target itself fails {', '.join(tests)}: not this run's to mend."
                   for tests in [failure.get("excused")] if tests)


def red_target_text(cmd, upstream, tip, output, where, piece=None):
    """What a red target's repair is told: the command (its red `piece`, `AK_SHARD=k/N`, named
    where the suite ran in pieces), where it fails, and what it printed there, read as a fixer
    reads a failed check -- indented, so nothing it printed reads as a heading or a fence of
    the task."""
    printed = "\n".join("    " + line for line in failing_blocks(output, where).splitlines())
    what = f"`{cmd}`" + (f", its piece AK_SHARD={piece}," if piece else "")
    return (f"{what} fails on {upstream} at {tip}, the target's own tip, whichever branch runs "
            f"it. What it printed there:\n\n{printed}")


def flaky_test_text(file, repo, upstream, seen):
    """Keep each failure and repeat together, even for the same test on the same tree."""
    tests, trees, observations = set(), set(), []
    for sight in seen:
        test, tree = sight["test"], sight["tree"]
        tests.add(test)
        trees.add(tree)
        logs = "\n".join(f"- {log}" for log in sight["logs"])
        observations.append(f"Tree `{tree}` / `{test}`:\n{logs}")
    shown = "\n\n".join(observations)
    return (f"For `{file}` in {repo}, the landing line saw a failure followed by a pass "
            f"on the same tree {len(seen)} times within a week ({len(tests)} distinct "
            f"test{'s' if len(tests) != 1 else ''} across {len(trees)} observed trees). "
            f"The line can test {upstream} directly or check candidates for it that may "
            "share unmerged changes. The observations alone cannot tell you what landed, "
            f"whether the whole group passed or what caused the failures.\n\n{shown}\n\n"
            "Compare what passed alone with what failed in context. One passing repeat "
            "doesn't rule out a flake. Use the logs and compare the observed trees with "
            f"{upstream} to show whether the problem occurs on the target or depends on "
            "a shared pending change. If only a pending change causes it, the fix belongs "
            "with that change. Never adjust a healthy test to work around it.\n\n"
            f"For a problem on the target, make `{file}` deterministic without weakening "
            "what it checks. Remove the cause in the tests or in the code they test. "
            "Never make them retry, skip them or loosen what they assert.")


def done_when_block(cmds):
    """The `## Done when` section a PR review's task and its fixer's share."""
    return "## Done when\n```bash\n" + (cmds[0] if cmds else "true   # AGENTS.md declares no tests:") + "\n```\n"


def fixer_words(round_dir, name):
    """What the fixer turn in that round said, for the record of the head it left: its
    answer, and the reason of a not-needed it handed in; '' without a turn.  Read where the
    turn wrote it, so a review resumed after a cut finds it too."""
    turn = turns.latest_worker_turn(round_dir, name)
    if turn is None:
        return ""
    answer = turn / "final.md"
    words = (turns.read_answer(answer) if answer.is_file() else "") or ""
    submitted = hand_in.read(turn / hand_in.FILE)
    closing = submitted.closing if submitted is not None else None
    if closing and closing["kind"] == "not-needed":
        words = f"{words}\n\nNot needed: {closing['why']}"
    return words.strip()


def fix_body(state, says, cmds, number):
    """What the fixer of a seat's own PR is told to do: make the pull request pass its review,
    with what the PR says (whole, as GitHub holds it) and the checks it must still pass, never
    the reviewer's goal."""
    return (f"# Fix PR #{number}: {state['title'].partition(': ')[2]}\n\n## Goal\nThe pull "
            "request passes its review: fix each finding below with the least change, on this "
            "branch, and keep its checks passing.\n\n"
            f"## The PR says\n{(says or '(no description)').strip()}\n\n{done_when_block(cmds)}")
