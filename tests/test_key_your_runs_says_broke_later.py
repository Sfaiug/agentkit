"""A reviewer counts tasks that broke at landing once each, as a share of tasks live."""

import json
import unittest

from fixtures.akscreen import ENV
from test_key_models_own_tables import WIDE, home_of


class YourRunsSaysBrokeLater(unittest.TestCase):
    def test_two_of_twenty_live_broke_after_review(self):
        teams = [("red", 1, 1, {"landing_breaks": 1}),
                 ("recovered", 1, 1, {"landing_breaks": 1, "changed_lines": None}),
                 ("flake", 1, 1, {"landing_flakes": 1, "changed_lines": None}),
                 ("rest", 22, 17, {"orchestrator_effort": "low", "landing_breaks": 0}),
                 ("few", 20, 19, {"reviewer": "echo"})]
        with home_of(teams) as home:
            shown = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
            self.assertEqual(shown.code, 0, shown.err)
            lines = shown.out.splitlines()
            start = next(i for i, line in enumerate(lines) if line.startswith("REVIEWER"))
            head, crux, echo = lines[start:start + 3]
            self.assertIn("taken back  broke later", head)
            at = head.index("broke later")
            self.assertEqual([row[at:at + len("broke later")].strip() for row in (crux, echo)],
                             ["10%", "-"])

            data = home.ak("models", "--json", env=ENV)
            self.assertEqual(data.code, 0, data.err)
            reviewers = json.loads(data.out)["own"]["reviewer"]
            self.assertEqual([(row["live"], row["broke"]) for row in reviewers],
                             [(20, 2), (19, 0)])


if __name__ == "__main__":
    unittest.main()
