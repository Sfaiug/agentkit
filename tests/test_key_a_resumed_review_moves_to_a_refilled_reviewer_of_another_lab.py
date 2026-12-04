"""A review entered again goes to a reviewer of another lab that got usage back during the
checks its resume ran.

The owner, 18 Nov 2026: "Reviewer and executor should come from different labs. I want this
to be the case if chosen models allow it."; 22 Nov: "Own lab reviews when spent"; 4 Dec, of a
refill during a resume's checks: "Close it (Recommended)".  alpha builds; seat, of alpha's lab,
and beta, of another, review: the models of
tests/test_key_a_reviewer_put_in_place_never_resumes_its_predecessor.py.  beta has room at
launch, reviews, and is killed in its turn.  Before `ak run resume` beta's window is spent, so
the resume picks seat; while a gate holds the resumed done-when, beta is refilled.  A review
whose record lists its `turns` then goes to beta, fresh in `reviewer-beta`, and so it does
where seat's own window ran out meanwhile too; one begun before turns were kept goes on with
seat.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, its
gate and marker staged as tests/test_key_a_replacement_that_wrote_nothing_is_no_writer.py
stages them.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from test_key_a_reviewer_put_in_place_never_resumes_its_predecessor import (
    DAY, _kill_strays, _refill, _stage)
from test_key_writer_reviews_only_without_room import meter, record, roles, until_true


def _resume(case, keep_turns=True, seat_spent=False):
    """beta reviews and is killed in its turn; resumed with beta spent, beta is refilled, and
    seat spent where `seat_spent`, while the resumed done-when waits on the gate, and the run
    passes.  The fakes, the run's directory and its record after the resume."""
    home, rig, fakes = _stage(case, ["seat", "beta"], claude=["work", "pass"], codex="pass")
    # The gate and marker sit in `.git`, which done-when's box binds, so nothing dirties the
    # worktree; the gate is absent at launch, so the launch's done-when passes.
    gate, marker = rig.path / ".git" / "ak-gate", rig.path / ".git" / "ak-interrupt"
    done_when = (f"test -f retry.txt && {{ test ! -f {gate} || "
                 f"{{ touch {marker}; while [ -f {gate} ]; do sleep 0.05; done; }}; }}",)
    picked = fakes["codex"].dir / "picked"
    fakes["codex"].behave({"sh": f"touch {picked}; sleep 60"})
    task = taskfile.write(home, rig.path, done_when=done_when)
    proc = home.spawn("run", str(task), "--no-merge")
    try:
        until_true(picked.exists, bound=60)
    finally:
        _kill_strays(home)
        proc.wait(timeout=30)
    run_dir = taskfile.only_run(home)
    state = record(run_dir)
    case.assertEqual(state["reviewer"], "beta")
    if not keep_turns:
        # a review begun before turns were kept
        state["review_pending"].pop("turns")
        (run_dir / "run.json").write_text(json.dumps(state))

    gate.touch()
    fakes["codex"].behave("pass")
    fakes["codex"].answer("usage", json.dumps({"meters": [meter(100, time.time() + DAY)],
                                               "error": None}))
    state_dir = home.path / ".agentkit" / "state"
    for lock in state_dir.glob("*-probe.lock"):
        lock.unlink()
    (state_dir / "usage.json").unlink(missing_ok=True)
    proc = home.spawn("run", "resume", run_dir.name)
    said = lambda: home.log("spawn-2.out").read_text() + home.log("spawn-2.err").read_text()
    try:
        until_true(lambda: marker.exists() or proc.poll() is not None)
        case.assertTrue(marker.exists(), said())
        case.assertEqual(record(run_dir)["reviewer"], "seat")
        _refill(home, fakes["codex"], "prov-b")
        if seat_spent:
            # `_refill`'s forced probe, reading a spent window
            _refill(home, fakes["claude"], "prov-a")
            fakes["claude"].answer("usage", json.dumps({
                "meters": [meter(100, time.time() + DAY)], "error": None}))
        gate.unlink()
        proc.wait(timeout=180)
    finally:
        _kill_strays(home)
    case.assertEqual(proc.returncode, 0, said())
    return fakes, run_dir, record(run_dir)


class ResumedReviewMovesToARefilledReviewerOfAnotherLab(unittest.TestCase):
    def test_a_review_with_its_turns_goes_to_beta_fresh(self):
        for seat_spent in (False, True):
            with self.subTest(seat_spent=seat_spent):
                fakes, run_dir, state = _resume(self, seat_spent=seat_spent)
                self.assertEqual(roles(fakes["claude"]), ["executor"])
                turned = [(run["role"], Path(run["argv"][4]).relative_to(run_dir).as_posix(),
                           run["argv"][5:]) for run in fakes["codex"].runs()]
                self.assertEqual(turned, [("reviewer", "round-1/reviewer-beta", [])])
                self.assertEqual(state["review"]["reviewer"], "beta")
                self.assertEqual((state["state"], state["verdict"]), ("pass", "PASS"))

    def test_a_review_begun_before_turns_were_kept_stays_with_seat(self):
        fakes, _, state = _resume(self, keep_turns=False)
        self.assertEqual(roles(fakes["claude"]), ["executor", "reviewer"])
        self.assertEqual(roles(fakes["codex"]), [])
        self.assertEqual(state["review"]["reviewer"], "seat")
        self.assertEqual((state["state"], state["verdict"]), ("pass", "PASS"))


if __name__ == "__main__":
    unittest.main()
