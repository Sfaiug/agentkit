"""The Limits tables by rounds and by first-review findings split each row's hours per merged task."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_first_issues_table import HEADING as ISSUES, NAME as RESCOPE, paid_home
from test_key_limits_rounds_table import HEADING as ROUNDS
from test_key_limits_size_table import drawn, opened
from test_key_models_json_counts_tasks_by_team import FAILED, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsTablesSplitTheirTime(unittest.TestCase):
    def test_equal_totals_show_where_each_group_spent_its_time(self):
        runs, reviews = [], []
        for rounds, issues, hours in [(1, 0, {"lander_wait_seconds": 5040}),
                                      (2, 3, {"executor_seconds": 1800, "reviewer_seconds": 7200})]:
            for n in range(20):
                name = f"fix-api-{rounds}-{n}"
                runs.append(run(name, 1, rounds_used=rounds, **hours, **({} if n < 10 else FAILED)))
                reviews.append((name, 1, "medium", "FAIL" if issues else "PASS", issues))
                if rounds == 2:
                    reviews.append((name, 2, "medium"))
        home = paid_home(self, {}, runs, reviews, "fix-api-1-0")
        # Both groups spent 75 hours across ten tasks live.
        columns = ("  tasks     merged               building  reviewing  own tests  waiting"
                   "         usage")
        waited = ("          20  50% 30–70  ───━━•━━───     2.0 h      1.0 h      0.5 h    4.0 h"
                  "  $0.55 · 1.2%")
        reviewed = ("          20  50% 30–70  ───━━•━━───     1.0 h      4.0 h      0.5 h    2.0 h"
                    "             -")
        # the rescoping table's share merged in their first run leaves no room for the bars
        issues = ["issues  tasks     merged  in first run  building  reviewing  own tests  waiting         usage",
                  "0          20  50% 30–70           50%     2.0 h      1.0 h      0.5 h    4.0 h  $0.55 · 1.2%",
                  "3          20  50% 30–70           50%     1.0 h      4.0 h      0.5 h    2.0 h             -"]
        for row, heading, table in [
                ("Review rounds", ROUNDS, ["rounds" + columns, "1" + waited, "2" + reviewed]),
                (RESCOPE, (f"{ISSUES} · last 30 days",), issues)]:
            with self.subTest(row=row):
                opened(self, home, row).wait(drawn(table, heading))


if __name__ == "__main__":
    unittest.main()
