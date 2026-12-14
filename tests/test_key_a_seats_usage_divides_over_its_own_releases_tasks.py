"""Each model's share of a seat's usage in `ak models --json` goes to the tasks and own
changes that recorded that model or none on their first run. If neither exists, all share it.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_seats_own_changes_take_their_share_of_its_usage import own, points
from test_key_models_json_counts_tasks_by_team import FAILED, raw_history, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters


class ASeatsUsageDividesOverItsOwnReleasesTasks(WeekMeters):
    seat = run_usage.ModelsJsonRunUsage.seat

    def runs(self, rows):
        # A day on each release so the meter fits each rate separately.
        self.read(72, 0)
        self.seat(60, 100_000, model="nova-6", orchestrator="nova", effort="high")
        self.read(48, 10)
        self.seat(36, 300_000, model="nova-7", orchestrator="nova", effort="high")
        self.read(24, 40)
        raw_history(self.home, rows, [])
        return self.answer(run_usage.TABLES)["runs"]

    def shares(self, unknown=0):
        found = self.runs([run(f"fix-{model}-{n}", 2, orchestrator_model=model)
                           for model, tasks in (("nova-6", 10), ("nova-7", 10), (None, unknown))
                           for n in range(tasks)])
        took = {team["orchestrator"]["model"]: team["usage"]["orchestrator"]["points"]["acme"]["Max"]
                for team in found["teams"]}
        # The JSON rounds each row to six significant digits.
        self.assertEqual(points(float(f"{sum(took.values()):.6g}")), found["usage"]["orchestrator"])
        return took

    def test_ten_tasks_of_each_release(self):
        self.assertEqual(self.shares(), {"nova-6": 10, "nova-7": 30})

    def test_twenty_more_tasks_of_unknown_release_share_in_both(self):
        self.assertEqual(self.shares(20), {"nova-6": 3.33333, "nova-7": 10, None: 26.6667})

    def test_a_crew_and_its_rows_sum_their_tasks_shares_beside_an_own_change(self):
        found = self.runs([run("fix-api", 2, orchestrator_model="nova-6", first_review_lines=10),
                           run("fix-cache", 2, orchestrator_model="nova-7", first_review_lines=150,
                               **FAILED),
                           {**own("pr-docs", 10), "orchestrator_model": "nova-7"}])
        crew, = found["crews"]
        self.assertEqual(crew["usage_live"]["orchestrator"], points(10))
        self.assertEqual([row["usage"]["orchestrator"] for row in
                          (crew, *crew["sizes"], *found["own_sizes"])],
                         [points(25), points(10), points(15), points(15)])

    def test_a_release_on_only_a_relaunch_shares_over_all_first_runs(self):
        self.seat(12, 3, model="nova-8", orchestrator="nova", effort="high")
        found = self.runs([run("fix-api", 2, orchestrator_model="nova-7", **FAILED),
                           run("retry-api", 1, change="fix-api", orchestrator_model="nova-6"),
                           run("fix-docs", 2, orchestrator_model="nova-8")])
        self.assertEqual({team["orchestrator"]["model"]: team["usage"]["orchestrator"]
                          for team in found["teams"]},
                         {"nova-7": points(35), "nova-8": {**points(5), "unrated": 3}})


if __name__ == "__main__":
    unittest.main()
