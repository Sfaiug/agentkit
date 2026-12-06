"""A review begun before its turns were kept is entered again as a listed one.

The owner, 6 Dec 2026, of reviews begun before turns were kept: "Close them too".  alpha
builds; seat, of alpha's lab, and beta, of another, review, staged as
tests/test_key_a_resumed_review_moves_to_a_refilled_reviewer_of_another_lab.py stages its
resume.  beta's first turn hands in a finding whose `--run` proof still reproduces and is
killed, and `turns` is taken out of the record before `ak run resume`.  The record is given
that turn, so whoever reviews next starts from its finding and its `done` alone fails the work:
beta refilled while the resumed done-when waits, fresh in `reviewer-beta`, or beta kept by the
resume.  Where `since` names that turn, the review has run none, and its next `done` passes.
Where an earlier review of the round ran on another session, the newest turn reads as this
review's: asked on 6 Dec 2026 whether to hand on nothing there instead, the owner: "Leave it".

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py.
"""

import json
import shlex
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter, taskfile
from fixtures.akbin import AK
from test_key_a_reviewer_put_in_place_never_resumes_its_predecessor import (
    DAY, _kill_strays, _refill, _stage)
from test_key_writer_reviews_only_without_room import meter, record, until_true

FINDING = fakeadapter.FAIL["hand_in"][0]


def _resume(case, beta_spent=False, since=False):
    """beta hands in FINDING and is killed in its turn; the record loses its `turns`, and with
    `since` names that turn where the review began.  Resumed with beta spent where
    `beta_spent`, beta refilled while the resumed done-when waits on the gate.  The run's exit,
    the codex turns after the resume as (directory, sessions resumed, hand-ins) and its record."""
    home, rig, fakes = _stage(case, ["seat", "beta"], claude="work", codex="pass")
    gate, marker = rig.path / ".git" / "ak-gate", rig.path / ".git" / "ak-interrupt"
    done_when = (f"test -f retry.txt && {{ test ! -f {gate} || "
                 f"{{ touch {marker}; while [ -f {gate} ]; do sleep 0.05; done; }}; }}",)
    picked = fakes["codex"].dir / "picked"
    fakes["codex"].behave({"sh": f"{shlex.quote(AK)} hand-in {shlex.join(FINDING)} "
                                 f"&& touch {picked}; sleep 60"})
    task = taskfile.write(home, rig.path, done_when=done_when, front={"rounds": 1})
    proc = home.spawn("run", str(task), "--no-merge")
    try:
        until_true(picked.exists, bound=60)
    finally:
        _kill_strays(home)
        proc.wait(timeout=30)
    run_dir = taskfile.only_run(home)
    state = record(run_dir)
    case.assertEqual(state["reviewer"], "beta")
    # a review begun before turns were kept
    state["review_pending"].pop("turns")
    if since:
        state["review_pending"]["since"] = str(run_dir / "round-1/reviewer")
    (run_dir / "run.json").write_text(json.dumps(state))

    fakes["codex"].behave("pass")
    if beta_spent:
        gate.touch()
        fakes["codex"].answer("usage", json.dumps({"meters": [meter(100, time.time() + DAY)],
                                                   "error": None}))
        state_dir = home.path / ".agentkit" / "state"
        for lock in state_dir.glob("*-probe.lock"):
            lock.unlink()
        (state_dir / "usage.json").unlink(missing_ok=True)
    proc = home.spawn("run", "resume", run_dir.name)
    said = lambda: home.log("spawn-2.out").read_text() + home.log("spawn-2.err").read_text()
    try:
        if beta_spent:
            until_true(lambda: marker.exists() or proc.poll() is not None)
            case.assertTrue(marker.exists(), said())
            case.assertEqual(record(run_dir)["reviewer"], "seat")
            _refill(home, fakes["codex"], "prov-b")
            gate.unlink()
        proc.wait(timeout=180)
    finally:
        _kill_strays(home)
    turned = [(Path(run["argv"][4]).relative_to(run_dir).as_posix(), run["argv"][5:],
               [h["argv"] for h in run["hand_ins"] if h["code"] == 0])
              for run in fakes["codex"].runs()]
    return proc.returncode, turned, record(run_dir), said()


class AnOlderReviewHandsItsRecordsToItsNextReviewer(unittest.TestCase):
    def assertFailsOnTheFinding(self, code, state, said):
        self.assertEqual((code, state["verdict"], state["review"]["reviewer"]),
                         (1, "FAIL", "beta"), said)
        self.assertEqual([r["what"] for r in state["review_records"] if r["kind"] == "finding"],
                         [FINDING[2]])

    def test_a_refilled_beta_takes_it_fresh_from_its_finding(self):
        code, turned, state, said = _resume(self, beta_spent=True)
        self.assertEqual(turned, [("round-1/reviewer-beta", [], [["done"]])])
        self.assertFailsOnTheFinding(code, state, said)

    def test_beta_kept_by_the_resume_goes_on_from_its_finding(self):
        code, turned, state, said = _resume(self)
        self.assertEqual([(where, hands) for where, _, hands in turned],
                         [("round-1/reviewer-attempt2", [["done"]])])
        self.assertFailsOnTheFinding(code, state, said)

    def test_a_review_that_ran_no_turn_yet_passes_on_its_done(self):
        code, turned, state, said = _resume(self, since=True)
        self.assertEqual([(where, hands) for where, _, hands in turned],
                         [("round-1/reviewer-attempt2", [["done"]])])
        self.assertEqual((code, state["verdict"], state["review"]["reviewer"]),
                         (0, "PASS", "beta"), said)


if __name__ == "__main__":
    unittest.main()
