"""A writer gives way only to an independent reviewer ahead of it in the current pick."""

import os
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from fixtures.hand_in import submitting
from agentkit import config, run, staffing, turns, usage


class SelfReview(Sandbox):
    def first_reviewer(self, writer_used, other_used, *, unavailable=False):
        used = {"nova-2": writer_used, "nova-1": other_used}
        cfg = {"providers": {"acme": {}},
               "models": {name: {"model": name, "provider": "acme", "effort": "high",
                                 "harness": name, "meter": name} for name in used}}
        readings = usage.Readings(acme={"meters": [
            {"name": name, "used": pct, "window_secs": 604800, "resets_at": time.time() + 302400}
            for name, pct in used.items()]})
        if unavailable:
            readings.harnesses = {"nova-2": "not logged in"}

        state = {"run_id": "fixture", "state": "running", "scratch": True, "base": None,
                 "rounds": 1, "round_summaries": [], "worktree": str(config.WORK),
                 "executor": "nova-2", "reviewer": "nova-2", "reviewers": list(used)}
        lp = run.Loop(cfg, config.RUNS / "fixture", state, {}, lambda _: None, config.WORK,
                      "Review the work.", [], "Fixture")
        lp.rnd = 1
        lp.round_dir.mkdir(parents=True)
        answer = submitting((0, "VERDICT: PASS", "sid", False))
        with patch.dict(os.environ, AGENTKIT_RUN="", AGENTKIT_RUN_DIR="", AK_PARENT_RUN="",
                        AK_RUN_LOG="", AK_RUN_DEPTH="0", AK_MAX_RUNS="0"), \
                patch.object(staffing, "collect_usage", return_value=readings), \
                patch.object(turns, "call_retrying", side_effect=answer) as turn:
            self.assertEqual(run.review(lp, "Work done.", True, "passed"), "PASS")
        return turn.call_args_list[0].args[1]

    def test_only_the_other_reviewer_runs_low(self):
        self.assertEqual(self.first_reviewer(40, 99), "nova-2")

    def test_both_have_room(self):
        self.assertEqual(self.first_reviewer(40, 40), "nova-1")

    def test_both_run_low(self):
        self.assertEqual(self.first_reviewer(99, 99), "nova-1")

    def test_the_writer_is_spent(self):
        self.assertEqual(self.first_reviewer(100, 99), "nova-1")

    def test_the_writers_harness_cannot_run(self):
        self.assertEqual(self.first_reviewer(40, 99, unavailable=True), "nova-1")


if __name__ == "__main__":
    unittest.main()
