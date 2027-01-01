"""`ak models --json` counts a stopped attempt's reviews and findings in the task's totals.
The earliest reviewed attempt supplies the first review, and every attempt's rounds count.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_tasks_attempts_before_its_first_verdict_count import STOPPED, by_team, run


class ATasksEarlierAttemptsReviewsCount(unittest.TestCase):
    def test_a_stopped_attempt_and_its_passing_relaunch(self):
        done = by_team.counted(
            [run("fix-api", 2, **STOPPED), run("fix-api-again", 1, change="fix-api")],
            [("fix-api", 1, "high", "FAIL", 2), ("fix-api-again", 1, "medium", "PASS", 1)],
            [(run_id, outcome) for run_id in ("fix-api", "fix-api-again")
             for outcome in (None, "conceded" if run_id == "fix-api" else "upheld")])
        self.assertEqual(done.code, 0, done.err)
        found = json.loads(done.out)["runs"]
        team, = found["teams"]
        self.assertEqual((team["reviews"], team["issues"]), (2, 3))
        self.assertEqual((team["findings"], team["false_alarms"]), (2, 1))
        self.assertEqual(team["reviewer"]["effort"], "high")
        self.assertEqual(team["first_pass"], 0)
        self.assertEqual([row["issues"] for row in found["first_issues"]], [2])
        self.assertEqual([row["rounds"] for row in found["rounds"]], [2])


if __name__ == "__main__":
    unittest.main()
