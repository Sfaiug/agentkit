"""A task launched by hand counts in the team line and both workers' rows.
Only the twenty tasks Nova planned count in its row.

The black-box test runs `AK_BIN` on the same history for both text and JSON.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akscreen import ENV
from test_key_models_own_tables import NOVA, WIDE, home_of


class TaskLaunchedByHand(unittest.TestCase):
    def test_the_team_counts_all_twenty_five_tasks(self):
        manual = {"orchestrator": None, "orchestrator_effort": None}
        with home_of([("nova", 20, 20, {}), ("manual", 5, 5, manual)]) as home:
            shown = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
            data = home.ak("models", "--json", env=ENV)

        self.assertEqual(shown.code, 0, shown.err)
        self.assertIn("Your team   25 tasks    100% merged", shown.out)
        self.assertRegex(shown.out, rf"(?m)^  ● {NOVA} high +20 ")
        self.assertRegex(shown.out, r"(?m)^  ■ Bolt 3 +max +25 ")
        self.assertRegex(shown.out, r"(?m)^  ■ Crux 2\[ +medium +25 ")

        self.assertEqual(data.code, 0, data.err)
        own = json.loads(data.out)["own"]
        self.assertEqual((own["team"]["live"], own["team"]["tasks"]), (25, 25))
        for role, model, tasks in (("orchestrator", "nova", 20), ("executor", "bolt-3", 25),
                                   ("reviewer", "crux-2", 25)):
            self.assertEqual([(row["model"], row["tasks"]) for row in own[role]], [(model, tasks)])


if __name__ == "__main__":
    unittest.main()
