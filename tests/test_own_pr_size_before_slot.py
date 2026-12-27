"""A PR too large for the seat is refused at launch, before it waits for a slot.

`ak run --review-pr` checks the PR's size in its preflight, beside its round budget: at the
seat's task threshold (`orchestrator_lines`, moved lines aside) or mostly a budget-failed PR's
lines, the launch is refused with the same sentence the review would end on, so the seat is told
to write a task at once instead of after the queue (16 Oct 2026: refused PRs had waited 34 hours in
all for a slot first).  A PR one a review already judged and somebody else's PR launch
whatever their size.  One yet to be judged waits its seat's turn among the new launches.
Offline, on the `fixtures.own_pr` stage.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.own_pr import OwnPr, URL
from agentkit import config, gate, record, run


class OwnPrSizeBeforeSlot(OwnPr):
    def test_a_pr_past_the_ceiling_is_refused_before_any_slot(self):
        self.hand_push(1)                               # 5000 added lines of fence.txt
        why, spawned, state = self.launch()
        self.assertIn("PR #7 adds 5000 lines", why)
        self.assertIn("Write it as a task", why)
        self.assertEqual(spawned, 0)
        self.assertEqual(state["state"], "error")
        self.assertIn("Write it as a task", state["error"])

    def test_a_pr_within_the_ceiling_is_launched(self):
        why, spawned, _ = self.launch()                 # one changed line
        self.assertEqual((why, spawned), (None, 1))

    def test_a_pr_waits_its_seats_turn_until_a_review_judged_it(self):
        task = {"run_id": "task", "queued_at": 1}       # launched before each, not started yet
        with patch.object(record, "review_off", return_value=True):
            unreviewed = self.launch()[2]               # nothing to review: it only lands
        first = self.launch()[2]
        with record.record(self.run_dir) as earlier:    # its round one, in a run before
            earlier.update(pr=URL, round_summaries=[{"round": 1, "verdict": "FAIL", "summary": ""}])
        again = self.launch()[2]
        self.assertEqual([gate.slot_order(state) < gate.slot_order(task)
                          for state in (unreviewed, first, again)], [True, False, True])

    def test_a_first_review_marks_the_pr_its_launch_took_for_its_own(self):
        opts, marks = {"--review-pr": URL}, []

        def marked():
            marks.append("own_pr" in record.read_state(self.run_dir))

        def unreachable(*_args, **_kw):
            marked()                                    # the queue reads the record meanwhile
            raise config.Error("no network")

        def wait(**older):                              # what an older ak's check left on it
            with record.record(self.run_dir) as waiting:
                waiting.update(state="queued", slot_waiting=True, slot_started_at=None, **older)
        for older, read in (({}, "fetch"), ({"own_pr": True}, "pr_view"), ({"own_pr": True}, "fetch")):
            wait(**older)
            with patch.object(run, read, unreachable), patch.object(run, "started_on", return_value="next"):
                self.assertFalse(run.judge_queued(self.run_dir, opts, lambda _: None, self.cfg))
            marked()
        wait(own_pr=True, judged_on="next")             # it ran beside this version's install
        with patch.object(run, "started_on", return_value="next"):
            self.assertFalse(run.judge_queued(self.run_dir, opts, lambda _: None, self.cfg))
        claiming = record.read_state(self.run_dir)
        with gate.admission(self.run_dir):
            marked()
            gate.claim_slot(claiming)
            marks.append("own_pr" in claiming)
        run.preflight(self.run_dir, opts, lambda _: None)
        marked()
        with patch.object(run, "viewer_login", side_effect=AssertionError("asked again")):
            self.assertEqual((marks, self.review(["PASS"])["own_pr"]), ([False] * 9, True))

    def test_a_review_that_gave_its_slot_back_keeps_its_place(self):
        with record.record(self.run_dir) as retrying:   # a model retry's wait, no verdict yet
            retrying.update(state="queued", slot_waiting=True, slot_started_at=1, own_pr=True,
                            own_orchestrator="opus")
        with gate.admission(self.run_dir):
            self.assertIs(record.read_state(self.run_dir)["own_pr"], True)

    def test_a_reviewed_pr_and_somebody_elses_launch_whatever_their_size(self):
        self.hand_push(1)
        earlier = config.RUNS / "own-pr-earlier"        # an earlier run spent round 1 on this PR
        earlier.mkdir()
        record.save_state(earlier, {"run_id": earlier.name, "state": "fail", "review_pr": URL, "pr": URL,
                                    "launched_session": "fix-api", "own_pr": True,
                                    "round_summaries": [{"round": 1, "verdict": "FAIL", "summary": ""}]})
        self.assertEqual(self.launch()[:2], (None, 1))
        record.save_state(earlier, {"run_id": earlier.name, "state": "stopped"})
        self.pr.update(author="stranger")
        self.assertEqual(self.launch()[:2], (None, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
