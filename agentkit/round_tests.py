"""The project's own tests a round runs once its reviewer passed it (`roundloop.chosen_tests`):
those its change edits, those that stopped the most landings, and up to one linked by a past edit.

It hides which they are.  First each file the change adds or edits (`suite_times.origins`) that
the project's time record (`suite_times`) times, whole or in parts, handed whole as the record
spells it -- or by its new path as git names it for a renamed file whose old path the record
names as git does; a test file the change adds has no time yet: the task's own check names it,
and landing runs it.  Then those landing checks of the last WINDOW were red on, flakes aside
(`history.test_audit`), each as the name the record times it by: its own, else its file's, for a
runner that reports a file's seconds and names the test that failed (`tests/a.py::test_b`).  A
name stands once, by the distinct runs its reds stopped, the most first, then quickest by
recorded time, then by name, as many as their recorded times fit in one piece of the suite: the
median piece of the latest landing check that ran it whole, or its slowest entry's time for a
suite that runs uncut or no landing ran whole in pieces yet.  A test taken by its own name whose
file is taken too is not handed, as the file runs it; the piece a ceiling, its time goes to no
other.  With the time left, one more can run from the preceding WINDOW, ranked the same way
by distinct merges sharing a changed path outside the known tests (`landing_history.past_edits`).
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

from decimal import Decimal
import os
from pathlib import Path
import time

from . import gitcall, history, landing_history, suite_times

# The landings looked back over: a ceiling on what a round spends, never a target, so a project
# whose landings were red on fewer tests runs fewer.
WINDOW = 14 * 86400


def _now():
    """The time WINDOW ends at.  An answer key names its clock in `AK_ROUND_CLOCK`, a file of Unix
    seconds; unset, the real clock."""
    clock = os.environ.get("AK_ROUND_CLOCK")
    return float(Path(clock).read_text()) if clock else time.time()


def _files(tests):
    return {test.partition("::")[0] for test in tests}


def chosen(lp):
    """(the target's `tests:` line, the tests of it the round runs), or None where the round has
    none to run or does not answer for this change: it answers for a task run and for the review
    of a seat's own PR (`own_pr`) with a checkout of its own (`worktrees.checkout_removable`),
    never for scratch or another's PR, and for a `--no-worktree` task run, which leaves out nothing
    on a target origin has none of.  For a file added or edited in place, a record's
    `./tests/a.py` is git's `tests/a.py`; for a renamed file, the record's name and git's old
    path are compared as text."""
    from . import deliver, gate, land, worktrees    # here, not at the top: they reach roundloop
    own = worktrees.checkout_removable(lp.state)
    if lp.scratch or (lp.state.get("review_pr") and not (lp.state.get("own_pr") and own)):
        return None
    line = gitcall.declared_suite(lp.wt, lp.upstream, ref=lp.state.get("target_sha"))
    times = suite_times.read(suite_times.handed(lp.wt)) if line else {}
    if not times:
        return None
    origins = suite_times.origins(lp.wt, lp.base_sha)
    repo, since = Path(lp.state["repo"]).name, _now() - WINDOW
    reds, piece, _ = history.test_audit(repo, since)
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
    edited = {file: path for file in timed if (path := os.path.normpath(file)) in same}
    tests = sorted((edited.keys() - held)
                   | {new for new, old in renamed.items() if old in timed and old not in held})
    # One piece of the suite, a ceiling as WINDOW is: a suite cut finer runs fewer.  One the
    # target runs uncut, whatever it ran as before, or no landing ran whole in pieces yet, its
    # slowest entry's time: the finest piece it could be cut into, so the top red always fits.
    # Decimal keeps decimal-second times (e.g. 10.1 + 30.2 in 40.3) from dropping an exact fit.
    budget = Decimal(str(piece if piece is not None and gate.names_shard(line)
                         else max(times.values())))

    def candidates(failures):
        stops = {}
        for test, ids in failures:
            name = test if test in times else test.partition("::")[0]
            if ids and name in times:
                stops.setdefault(name, set()).update(ids)
        for name in sorted(stops, key=lambda name: (-len(stops[name]), times[name], name)):
            file = name.partition("::")[0]
            cost = Decimal(str(times[name]))
            # A compatibility symlink can leave a renamed file's old path on disk.
            if (spent + cost <= budget and name not in held and renamed.get(file) not in held
                    and file not in tests and file not in moved
                    and os.path.isfile(os.path.join(lp.wt, file))):
                yield name, cost

    spent, taken = Decimal(0), []
    for name, cost in candidates((test, red["landings"]) for test, red in reds.items()):
        taken.append(name)
        spent += cost
    tests += [name for name in taken if not ("::" in name and name.partition("::")[0] in taken)]
    # Failures can identify tests before the runner has timed them.
    known = timed | red_files | _files(reds)
    paths = {new for new, old in origins.items() if new not in known and old not in known}
    paths.difference_update(edited.values())
    past = landing_history.past_edits(repo, paths, since - WINDOW, since)
    # Don't replace a chosen case with its file. Only runner names split at ::, since
    # a renamed test's literal Git path can also contain ::.
    covered = set(tests) | _files(taken)
    for name, _ in candidates(past.items()):
        if name not in covered:
            tests.append(name)
            break
    return (line, tests) if tests else None
