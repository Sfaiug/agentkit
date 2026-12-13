"""A review at no recorded effort counts only under a reviewer marked at no effort; a task whose
first run never reached a review counts under the reviewer's model at any effort."""

import sys
import unittest
from pathlib import Path

from fixtures.akbin import AK, Home

COUNTS = """
from agentkit import own

def team(effort, reviewed, tasks):
    return {**own.summed([]), "tasks": tasks, "outcomes": {},
            "orchestrator": {"name": "nova", "model": "nova", "effort": "high"},
            "executor": {"name": "bolt", "model": "bolt", "effort": "high"},
            "reviewer": {"name": "crux", "model": "crux", "effort": effort,
                         "reviewed": reviewed}}

teams = [team("medium", True, 2), team(None, False, 3), team(None, True, 4)]
for effort in ("medium", None):
    marks = {"orchestrator": {}, "executor": {(None, "bolt", None, "high"): True},
             "reviewer": {(None, "crux", None, effort): True}}
    rows = own.by_role(teams, marks, {}, {}, opened=marks)
    print(rows["executor"][0]["tasks"])
"""


class ReviewEffort(unittest.TestCase):
    def test_the_builder_counts_a_review_at_no_effort_only_under_no_effort(self):
        with Home() as home:
            done = home.run(sys.executable, "-c", COUNTS, cwd=Path(AK).resolve().parents[1])
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.out.splitlines(), ["5", "7"])


if __name__ == "__main__":
    unittest.main()
