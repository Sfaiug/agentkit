"""Only the opening rows of `your runs` appear in `ak models`. JSON keeps the full history."""

import json
import unittest

from fixtures.akscreen import ENV
from test_key_models_own_tables import WIDE, home_of


class ModelsOpeningRows(unittest.TestCase):
    def test_unmarked_reviewers_need_twenty_tasks_at_a_recorded_effort(self):
        teams = [("echo", 20, 20, {"reviewer": "echo"}),
                 ("gale", 2, 2, {"reviewer": "gale"})]

        def reviewed(run_id, *_):
            return [(run_id, 1, "medium" if run_id.startswith("fix-echo-") else None)]

        with home_of(teams, reviewed) as home:
            shown = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
            data = home.ak("models", "--json", env=ENV)
        self.assertEqual(shown.code, 0, shown.err)
        self.assertEqual(data.code, 0, data.err)
        reviewers = json.loads(data.out)["own"]["reviewer"]
        self.assertEqual([(row["model"], row["effort"], row["tasks"])
                          for row in reviewers if not row["in_use"]],
                         [("echo", "medium", 20), ("gale", None, 2)])
        self.assertIn("□ echo medium", " ".join(shown.out.split()))
        self.assertNotIn("gale", shown.out)


if __name__ == "__main__":
    unittest.main()
