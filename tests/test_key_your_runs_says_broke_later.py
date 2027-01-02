"""A reviewer counts tasks that broke after its review, before the merge or after it (since 26 Dec
2026 the full tests follow the merge), once each, as a share of tasks live."""

import json
import unittest

from fixtures.akscreen import ENV
from test_key_models_own_tables import WIDE, home_of


class YourRunsSaysBrokeLater(unittest.TestCase):
    def test_four_of_twenty_live_broke_after_review(self):
        teams = [("red", 1, 1, {"landing_breaks": 1}),
                 ("recovered", 1, 1, {"landing_breaks": 1, "landing_flakes": 0, "changed_lines": None}),
                 ("flake", 1, 1, {"landing_breaks": 0, "landing_flakes": 1, "changed_lines": None}),
                 ("merged", 1, 1, {"broke_after_merge": "tip", "changed_lines": None, "merge_sha": "a" * 40}),
                 ("both", 1, 1, {"landing_breaks": 1, "broke_after_merge": "health",
                                  "changed_lines": None, "live_at": 1}),
                 ("sound", 1, 1, {"broke_after_merge": "", "changed_lines": None, "merge_observed_at": 1}),
                 ("rest", 19, 14, {"orchestrator_effort": "low", "landing_breaks": 0}),
                 ("few", 20, 19, {"reviewer": "echo"})]
        with home_of(teams) as home:
            shown = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
            self.assertEqual(shown.code, 0, shown.err)
            lines = shown.out.splitlines()
            start = next(i for i, line in enumerate(lines) if line.startswith("  reviews"))
            head, crux, echo = lines[start:start + 3]
            self.assertIn("false alarms  broke later", head)
            at = head.index("broke later")
            self.assertEqual([row[at:at + len("broke later")].strip() for row in (crux, echo)],
                             ["20%", "–"])

            data = home.ak("models", "--json", env=ENV)
            self.assertEqual(data.code, 0, data.err)
            reviewers = json.loads(data.out)["own"]["reviewer"]
            self.assertEqual([(row["live"], row["broke"]) for row in reviewers],
                             [(20, 4), (19, 0)])

    def test_a_break_proves_a_merge_only_since_flakes_are_tracked(self):
        legacy = {"landing_breaks": 1}
        recovered = {"landing_breaks": 1, "landing_flakes": 0, "changed_lines": None}
        for fields, merged in ((legacy, 0), (recovered, 1)):
            with self.subTest(fields=fields), home_of(
                    [("red", 1, merged, fields)], lambda run_id, *_: [(run_id, 1, "medium")]) as home:
                data = home.ak("models", "--json", env=ENV)
                self.assertEqual(data.code, 0, data.err)
                result = json.loads(data.out)
                self.assertEqual(result["live"]["bolt @ max"]["execute"],
                                 {"runs": 1, "round_1": 100 * merged})
                team, = result["runs"]["teams"]
                self.assertEqual((team["first_run"], team["live"], team["broke"]), (merged,) * 3)


if __name__ == "__main__":
    unittest.main()
