"""A merge counts before live confirmation. A plan line counts once across attempts."""

import json
import unittest

from fixtures.akscreen import ENV
from test_key_limits_first_issues_table import paid_home
from test_key_models_json_counts_tasks_by_team import FAILED, run
from test_key_models_orchestrator_columns import shown
from test_key_models_own_tables import COSTS, PLAN_LINES


class DeliveryMergeLabels(unittest.TestCase):
    def test_merges_and_usage_across_attempts(self):
        # Line 0 gets a new task, line 1 a relaunch, line 2 never merges, line 3 merges twice.
        runs = [run(f"fix-{n}", 3, session="acme", plan_line=f"Line {n}", live_at=None,
                    **(FAILED if n < 3 else {})) for n in range(20)]
        runs += [run("retry", 2, session="acme", plan_line="Line 0"),
                 run("relaunch", 2, change="fix-1"),
                 run("another", 1, session="acme", plan_line="Line 3")]
        reviews = [(r["run_id"], 1, "medium", r["verdict"], 0) for r in runs]
        home = paid_home(self, {}, runs, reviews, "fix-2", model="bolt")

        result = home.ak("models", "--json", env=ENV)
        self.assertEqual(result.code, 0, result.err)
        row, = [r for r in json.loads(result.out)["own"]["orchestrator"] if r["tasks"]]
        self.assertEqual((row["tasks"], row["live"], row["outcomes"], row["outcomes_live"]),
                         (22, 20, 20, 19))

        # All 12 points of usage came from the unsuccessful task. Divide by the 20 merges.
        folded = shown(home, 40)
        self.assertIn("  tasks 22  merged 91% 72–97", folded)
        self.assertIn("  plan lines 95%  answers in -", folded)
        for width, lines in ((40, folded), (120, shown(home))):
            with self.subTest(width=width):
                self.assertTrue(all(len(line) <= width for line in lines), lines)
                text = " ".join(" ".join(lines).split())
                self.assertIn("20 of 22 tasks merged", text)
                self.assertIn("$0.28 per merged task", text)
                self.assertIn("$0.28 · 0.6%", text)
                self.assertIn(PLAN_LINES, text)
                self.assertIn(COSTS[1], text)
                self.assertNotIn("went live", text)
                self.assertNotIn("per task live", text)


if __name__ == "__main__":
    unittest.main()
