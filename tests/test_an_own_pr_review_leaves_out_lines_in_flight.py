"""The review of a seat's own PR leaves out each open plan line another run or job of the seat
still serves, the set a launch refuses to claim again (`run.claimed_plan_lines`), and lists it
again once that work ends.  The review's own run serves no line, so it hides none.

Offline, on the `fixtures.own_pr` stage: a real PR branch and remote; GitHub, the reviewer,
the fixer, seats and processes are fakes.
"""

import json
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.own_pr import OwnPr
from agentkit import config, plan, record, run


class AnOwnPrReviewLeavesOutLinesInFlight(OwnPr):
    def setUp(self):
        super().setUp()
        here = plan.named(self.repo)
        self.api, self.ui, self.fence = (
            plan.compose(what, f"check: `{check}`", here, "2026-12-03 09:00", None)
            for what, check in (("the api answers", "test -f api.txt"),
                                ("the ui loads", "test -f ui.txt"),
                                ("the fence holds", "test -f fence.txt")))
        plan.write("fix-api", [self.api, self.ui, self.fence])
        self.task_run = config.RUNS / "fix-the-api"
        self.task_run.mkdir()
        record.save_state(self.task_run, {"run_id": self.task_run.name, "state": "running",
                                          "launched_session": "fix-api",
                                          "plan_line": self.link(self.api),
                                          **record.process_owner()})
        self.job = config.JOBS / "fix-the-ui"
        self.job.mkdir(parents=True)
        self.receipt = {"job_id": self.job.name, "seat": "fix-api", "finished_at": None,
                        "tasks": [{"name": "fix-the-ui", "state": "running",
                                   "plan_line": self.link(self.ui)}]}
        (self.job / "job.json").write_text(json.dumps(self.receipt))

    @staticmethod
    def link(line):
        return plan.link(plan.LINE.match(line))

    def claims(self, line):
        """What the launch gate says to a new task whose check is `line`'s."""
        check = plan.LINE.match(line)["check"]
        try:
            return run.claim_plan_line("fix-api", Path("next.md"), [check],
                                       run.claimed_plan_lines("fix-api"))
        except config.Error as refused:
            return str(refused)

    def fix(self, lp):
        # both tasks end while the fixer works: their lines are free to claim again
        with record.record(self.task_run) as state:
            state["state"] = "fail"
        self.receipt.update(finished_at=1)
        (self.job / "job.json").write_text(json.dumps(self.receipt))
        super().fix(lp)

    def test_lines_in_flight_are_left_out_until_their_work_ends(self):
        for line in (self.api, self.ui):
            self.assertIn("already serves", self.claims(line))
        self.assertEqual(self.claims(self.fence), self.link(self.fence))

        self.review(["FAIL", "PASS"])
        first, second = self.prompts
        self.assertIn("## The plan this PR serves", first)
        self.assertIn(self.fence, first)        # the review's own run, going, holds no line
        self.assertNotIn(self.api, first)
        self.assertNotIn(self.ui, first)

        for line in (self.api, self.ui, self.fence):
            self.assertEqual(self.claims(line), self.link(line))
            self.assertIn(line, second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
