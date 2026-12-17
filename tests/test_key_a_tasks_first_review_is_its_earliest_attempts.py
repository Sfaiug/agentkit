"""A task's rounds and first review start at its earliest reviewed attempt (`ak models --json`).

Black-box: `fixtures.akbin.Home` via `WeekMeters`, runs and reviews in history.db; judged by
`ak models --json`'s output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_counts_tasks_by_team import STOPPED, raw_history, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import WeekMeters


class ATasksFirstReviewIsItsEarliestAttempts(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def test_stopped_attempt_and_single_run(self):
        # acme/Max: 100 points per million tokens of anvil-1
        self.read(50, 10)
        self.seat(45, 100_000)
        self.read(40, 20)
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-api", role="executor")
        self.turn(35, (10_000, 0, 0, 0), run_id="fix-api-again", role="executor")
        self.turn(35, (10_000, 0, 0, 0), run_id="fix-docs", role="executor")
        raw_history(
            self.home,
            [run("fix-api", 2, orchestrator="vega", executor="dune", reviewer="anvil",
                 reviewer_harness="echo", reviewer_model="anvil-1", **STOPPED),
             run("fix-api-again", 1, change="fix-api", reviewer="crux",
                 reviewer_harness="chime", reviewer_model="crux-2"),
             run("fix-docs", 1, reviewer="crux", reviewer_harness="chime",
                 reviewer_model="crux-2")],
            [("fix-api", 1, "high", "FAIL", 2, "echo", "anvil-1"),
             ("fix-api-again", 1, "medium", "PASS", 0, "chime", "crux-2"),
             ("fix-docs", 1, "medium", "PASS", 0, "chime", "crux-2")])
        found = self.answer(TABLES)["runs"]
        by_reviewer = {team["reviewer"]["name"]: team for team in found["teams"]}
        self.assertEqual(set(by_reviewer), {"anvil", "crux"})
        # Example: stopped attempt failed with 2 issues, relaunch passed round 1 and merged.
        # Reviewer comes from the stopped attempt; orchestrator and executor stay from the relaunch.
        relaunched = by_reviewer["anvil"]
        self.assertEqual((relaunched["orchestrator"]["name"], relaunched["executor"]["name"]),
                         ("nova", "bolt"))
        self.assertEqual(relaunched["reviewer"], {"name": "anvil", "effort": "high",
                                                  "harness": "echo", "model": "anvil-1"})
        self.assertEqual((relaunched["tasks"], relaunched["first_run"], relaunched["live"],
                          relaunched["first_pass"], relaunched["reviews"], relaunched["issues"],
                          relaunched["hours"]["build"]), (1, 1, 1, 0, 2, 2, 2))
        self.assertEqual(relaunched["usage"]["executor"],
                         {"points": {"acme": {"Max": 3}}, "unrated": 0})
        self.assertEqual(([r["issues"] for r in relaunched["first_issues"]],
                          [r["rounds"] for r in relaunched["rounds"]]), ([2], [2]))
        # Single-run task stays unchanged.
        single = by_reviewer["crux"]
        self.assertEqual(single["reviewer"], {"name": "crux", "effort": "medium",
                                              "harness": "chime", "model": "crux-2"})
        self.assertEqual((single["tasks"], single["first_run"], single["live"],
                          single["first_pass"], single["reviews"], single["issues"],
                          single["hours"]["build"]), (1, 1, 1, 1, 1, 0, 1))
        self.assertEqual(single["usage"]["executor"],
                         {"points": {"acme": {"Max": 1}}, "unrated": 0})
        self.assertEqual(([r["issues"] for r in single["first_issues"]],
                          [r["rounds"] for r in single["rounds"]]), ([0], [1]))

    def test_extra_rounds_and_legacy_review_from_stopped_attempt(self):
        raw_history(
            self.home,
            [run("fix-cache", 2, reviewer="anvil", reviewer_harness="echo",
                 reviewer_model="anvil-1", policy='{"review_rounds": 1}', **STOPPED),
             run("fix-cache-again", 1, change="fix-cache", reviewer="crux",
                 reviewer_harness="chime", reviewer_model="crux-2",
                 policy='{"review_rounds": 3}')],
            [("fix-cache", 1, "high", "FAIL", 3), ("fix-cache", 2, "high", "FAIL", 1),
             ("fix-cache-again", 1, "medium", "PASS", 0, "chime", "crux-2")])
        found = self.answer(TABLES)["runs"]
        team, = found["teams"]
        self.assertEqual(team["reviewer"], {"name": "anvil", "effort": "high",
                                            "harness": "echo", "model": "anvil-1"})
        self.assertEqual(([r["rounds"] for r in found["rounds"]],
                          [r["rounds"] for r in found["extra_rounds"]],
                          [r["issues"] for r in found["first_issues"]]), ([3], [1], [3]))


if __name__ == "__main__":
    unittest.main()
