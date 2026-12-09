"""`ak models --json`'s `runs` (tests/test_key_models_json_counts_tasks_by_team.py) hold every
share of an orchestrator's usage and every hour exact, so any grouping of the same tasks adds up
the same: an orchestrator's tokens no board rates shared as its points are, and a row's hours the
exact sum of the seconds its runs recorded, over 3600.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_answer.py sets it up, the
runs written into the Home's history.db; judged by the output and exit code.  Fails against
/bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_counts_tasks_by_team as by_team
from test_key_models_json_counts_tasks_by_team import counted, run
from test_key_models_json_week_meters import WeekMeters
import test_key_models_json_run_usage as run_usage


class LedgerAddsUpExactly(WeekMeters):
    seat = run_usage.ModelsJsonRunUsage.seat
    teams = by_team.ModelsJsonTeamUsage.teams

    def test_two_teams_hold_half_each_of_their_orchestrator_s_3_unrated_tokens(self):
        # anvil-9 no board rates; the two teams one crew, as only the builder's model differs
        self.seat(35, 3, model="anvil-9", orchestrator="nova", effort="high")
        found = self.teams([run("fix-api", 2, executor_model="bolt-1", first_review_lines=50),
                            run("fix-docs", 1, executor_model="bolt-2", first_review_lines=150)])
        self.assertEqual([team["usage"]["orchestrator"]["unrated"] for team in found["teams"]],
                         [1.5, 1.5])
        self.assertEqual(sum(row["usage"]["orchestrator"]["unrated"] for row in found["sizes"]), 3)

    def test_23_tasks_of_180_s_building_are_1_15_hours_in_their_team_and_size(self):
        done = counted([run(f"fix-{n}", 1 + n / 100, executor_seconds=180, first_review_lines=10)
                        for n in range(23)], [])
        self.assertEqual(done.code, 0, done.err)
        runs = json.loads(done.out)["runs"]
        self.assertEqual([row["hours"]["build"] for row in (*runs["teams"], *runs["sizes"])],
                         [1.15, 1.15])


if __name__ == "__main__":
    unittest.main()
