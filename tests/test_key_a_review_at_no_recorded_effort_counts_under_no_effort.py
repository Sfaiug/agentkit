"""A review at no recorded effort counts only under a reviewer marked at no effort; a task that
never reached a review counts for its builder alone, once, under the reviewer it was given: at the
effort that one was drawn at, at any where its run recorded none."""

import sys
import unittest
from pathlib import Path

from fixtures.akbin import AK, Home

COUNTS = """
from agentkit import own

def team(effort, reviewed, tasks, given=None):
    return {**own.summed([]), "tasks": tasks,
            "orchestrator": {"name": "nova", "model": "nova", "effort": "high"},
            "executor": {"name": "bolt", "model": "bolt", "effort": "high"},
            "reviewer": {"name": "crux", "model": "crux", "effort": effort,
                         "reviewed": reviewed, "given": given}}

teams = [team("medium", True, 2), team(None, False, 3), team(None, True, 4),
         team(None, False, 10, "medium"), team("high", True, 20), team(None, False, 40, "high")]
for efforts in (["medium"], [None], ["high"], ["medium", "high"]):
    marks = {"orchestrator": {}, "executor": {(None, "bolt", None, "high"): True},
             "reviewer": {(None, "crux", None, effort): True for effort in efforts}}
    rows = own.by_role(teams, marks, {}, {}, opened=marks, all_rows=True)
    print(rows["executor"][0]["tasks"], *(row["tasks"] for row in rows["reviewer"][:len(efforts)]))
"""


class ReviewEffort(unittest.TestCase):
    def test_the_builder_counts_a_task_once_under_the_reviewer_that_read_it_or_was_given_it(self):
        with Home() as home:
            done = home.run(sys.executable, "-c", COUNTS, cwd=Path(AK).resolve().parents[1])
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(done.out.splitlines(), ["15 2", "7 4", "63 20", "75 2 20"])


if __name__ == "__main__":
    unittest.main()
