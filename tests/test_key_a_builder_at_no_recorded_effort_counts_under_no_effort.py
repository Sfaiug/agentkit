"""A reviewer counts only tasks built at the marked builder effort."""

import sys
import unittest
from pathlib import Path

from fixtures.akbin import AK, Home

COUNTS = """
from agentkit import own

def team(effort, tasks):
    return {**own.summed([]), "tasks": tasks, "outcomes": {},
            "orchestrator": {"name": "nova", "model": "nova", "effort": "high"},
            "executor": {"name": "bolt", "model": "bolt", "effort": effort},
            "reviewer": {"name": "crux", "model": "crux", "effort": "medium"}}

teams = [team("high", 2), team(None, 3)]
for effort in ("high", None):
    marks = {"orchestrator": {}, "executor": {(None, "bolt", None, effort): True},
             "reviewer": {(None, "crux", None, "medium"): True}}
    rows = own.by_role(teams, marks, {}, {}, opened=marks)
    print(rows["reviewer"][0]["tasks"])
"""


class BuilderEffort(unittest.TestCase):
    def test_the_reviewer_counts_only_the_marked_effort(self):
        with Home() as home:
            done = home.run(sys.executable, "-c", COUNTS, cwd=Path(AK).resolve().parents[1])
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.out.splitlines(), ["2", "3"])


if __name__ == "__main__":
    unittest.main()
