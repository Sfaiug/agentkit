"""A task counts under the reviewer that wrote its first review, even after a handover."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_counts_tasks_by_team import run
from test_key_models_json_own_rows import own_of


class FirstReviewer(unittest.TestCase):
    def test_handover_and_unreviewed_task(self):
        assigned = {"reviewer": "anvil", "reviewer_harness": "echo",
                    "reviewer_model": "anvil-1", "reviewer_effort": "max"}
        runs = [run(name, 1, **assigned) for name in ("fix-api", "fix-cache", "fix-docs")]
        reviews = [("fix-api", None, None, "FAIL", 9, "chime", "atlas-1"),
                   ("fix-api", 1, "high", "FAIL", 3, "echo", "crux-2"),
                   ("fix-api", 2, "max", "PASS", 0, "echo", "anvil-1"),
                   ("fix-cache", 0, "low", "FAIL", 8, "chime", "atlas-1"),
                   ("fix-cache", 1, "high", "FAIL", 2, "echo", "brim-2"),
                   ("fix-cache", 2, "max", "PASS", 0, "echo", "anvil-1")]
        done = own_of(runs, reviews)
        self.assertEqual(done.code, 0, done.err)
        found = json.loads(done.out)
        self.assertCountEqual(
            [(team["reviewer"], team["issues"]) for team in found["runs"]["teams"]],
            [({"name": "anvil", "harness": "echo", "model": "crux-2", "effort": "high"}, 3),
             ({"name": "anvil", "harness": "echo", "model": "brim-2", "effort": "high"}, 2),
             ({"name": "anvil", "harness": "echo", "model": "anvil-1", "effort": "max"}, 0)])
        self.assertCountEqual(
            [(row["model"], row["effort"], row["issues"]) for row in found["own"]["reviewer"]
             if row["issues"]], [("crux-2", "high", 3), ("brim-2", "high", 2)])

    def test_harness_and_model_come_from_one_row(self):
        runs = [run(name, 1, reviewer_harness="echo", reviewer_model="anvil-1",
                    reviewer_effort="high")
                for name in ("pick", "model", "legacy", "zero", "no-round")]
        reviews = [("pick", 2, "high", "PASS", 0, "echo", "anvil-1"),
                   ("pick", 1, "high", "FAIL", 1, "chime", None),
                   ("pick", 1, "max", "PASS", 0, "echo", "anvil-1"),
                   ("model", 1, "high", "PASS", 0, None, "crux-2"),
                   ("legacy", 1, "high"),
                   ("zero", 0, "high", "PASS", 0, "chime", "crux-2"),
                   ("no-round", None, "high", "PASS", 0, "chime", "crux-2")]
        done = own_of(runs, reviews)
        self.assertEqual(done.code, 0, done.err)
        self.assertCountEqual(
            [(team["reviewer"]["harness"], team["reviewer"]["model"], team["tasks"])
             for team in json.loads(done.out)["runs"]["teams"]],
            [("chime", None, 1), (None, "crux-2", 1), ("echo", "anvil-1", 3)])


if __name__ == "__main__":
    unittest.main()
