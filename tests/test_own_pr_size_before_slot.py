"""A PR too large for the seat is refused at launch, before it waits for a slot.

`ak run --review-pr` checks the PR's size in its preflight, beside its round budget: at the
seat's task threshold (`orchestrator_lines`, moved lines aside) or mostly a budget-failed PR's
lines, the launch is refused with the same sentence the review would end on, so the seat is told
to write a task at once instead of after the queue (16 Oct 2026: refused PRs had waited 34 hours in
all for a slot first).  A PR one a review already judged and somebody else's PR launch
whatever their size.  A new launch takes its seat's turn, as a task's does.
Offline, on the `fixtures.own_pr` stage.
"""

import os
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
        self.assertNotIn("repo", state)
        self.assertIn("Write it as a task", state["error"])

    def test_a_pr_within_the_ceiling_is_launched(self):
        why, spawned, _ = self.launch()                 # one changed line
        self.assertEqual((why, spawned), (None, 1))

    def test_review_uses_the_checked_checkout_price(self):
        os.environ.pop("AK_MAX_RUNS")
        os.environ["AK_HOST_READINGS"] = "{}"
        for name in (".slots.lock", ".slots.queue"):
            (config.RUNS / name).touch()
        why, spawned, state = self.launch()
        self.assertEqual((why, spawned, state["state"]), (None, 1, "queued"))
        self.assertNotIn("own_pr", state)

        prior = str(self.root / "other" / self.repo.name)
        prices = {prior: 2200, str(self.repo): 350}

        def measured(forecasts):
            forecasts.update(prices)
            return 1000

        def admits(candidate, room, first=False, holders=()):
            readings = {"slice_memory_used_mb": 4096 - room, "slice_memory_high_mb": 4096}
            return gate._gates_admit(candidate.copy(), readings, first, holders)

        with patch.object(gate.history, "recent_peak_rss_mb", measured):
            self.assertTrue(admits(state, 350))
            self.assertFalse(admits(state, 349))
            self.assertTrue(admits({"run_id": "next"}, 1350, holders=[state]))
            self.assertFalse(admits({"run_id": "next"}, 1349, holders=[state]))
            del prices[str(self.repo)]
            self.assertFalse(admits(state, 999))
            self.assertTrue(admits(state, 1000))
            prices[str(self.repo)] = 2200
            self.assertFalse(admits(state, 2199))
            self.assertFalse(admits(state, 2199, first=True))
            self.assertTrue(admits(state, 2200))

        directory = config.RUNS / state["run_id"]
        with record.record(directory) as saved:
            saved["repo"] = prior
        run.preflight(directory, {"--review-pr": URL}, lambda _: None, validate=self.assertIsNotNone)
        self.assertEqual(record.read_state(directory)["repo"], prior)

    def test_a_new_launch_takes_its_seats_turn(self):
        task = {"run_id": "task", "queued_at": 1}       # launched before both, not started yet
        new = self.launch()[2]
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {"reviewers": []})
        unreviewed = self.launch()[2]                   # nothing to review: it only lands
        self.assertEqual([(record.review_off(state), gate.slot_order(state) < gate.slot_order(task))
                          for state in (new, unreviewed)], [(False, False), (True, False)])

    def test_its_review_marks_it_and_the_mark_stays(self):
        def marked():                                   # at launch, and once each version it waits on
            run.preflight(self.run_dir, {"--review-pr": URL}, lambda _: None)
            return "own_pr" in record.read_state(self.run_dir)
        launched = marked(), marked()
        with patch.object(run, "viewer_login", side_effect=AssertionError("asked again")):
            self.assertTrue(self.review(["PASS"])["own_pr"])
        self.assertEqual((launched, marked()), ((False, False), True))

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
        with patch.object(run, "checkout_for", side_effect=AssertionError("external checkout")):
            why, spawned, state = self.launch()
        self.assertEqual((why, spawned), (None, 1))
        self.assertNotIn("repo", state)


if __name__ == "__main__":
    unittest.main(verbosity=2)
