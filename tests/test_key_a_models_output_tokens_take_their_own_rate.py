"""A plan's days can give each model's output its own rate apart from all other tokens.
Where the days cannot tell them apart, both take the rate fitted on the model's total.

Black-box through `ak models --json`, with the same Home as test_key_models_json_run_usage.py.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters

TABLES = {**run_usage.TABLES,
          "seat_usage": run_usage.TABLES["seat_usage"] + ", input, cache_write, cache_read, output"}
M = 1_000_000


class AModelsOutputTokensTakeTheirOwnRate(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn

    def seat(self, ago, tokens, counts=(None,) * 4):
        run_usage.ModelsJsonRunUsage.seat(self, ago, tokens)
        self.rows["seat_usage"][-1] += counts

    def test_a_million_output_tokens_take_ten_points_and_a_million_cache_reads_one(self):
        self.read(72, 0)
        self.seat(49, M, (0, 0, 0, M))
        self.read(48, 10)
        self.seat(25, 10 * M, (0, 0, 10 * M, 0))
        self.read(24, 20)
        self.turn(20, (0, 0, 0, M), run_id="fix-api")
        self.turn(19, (0, 0, M, 0), run_id="fix-docs", role="reviewer")
        self.seat(18, M)     # no counts kept, all other
        answer = self.answer(TABLES)
        self.assertEqual(answer["week_meters"]["acme"]["Max"], {
            "points": 20, "counted": 1, "tokens": {"anvil-1": {"output": M, "other": 10 * M}},
            "rates": {"anvil-1": {"output": 10, "other": 1}}})
        self.assertEqual(answer["runs"]["usage"], {
            "executor": {"points": {"acme": {"Max": 10}}, "unrated": 0},
            "reviewer": {"points": {"acme": {"Max": 1}}, "unrated": 0},
            "orchestrator": {"points": {"acme": {"Max": 21}}, "unrated": 0}})

    def test_one_proportion_every_day_fits_one_rate_on_the_daily_totals(self):
        self.read(48, 0)
        self.turn(25, (M, M, 0, M))
        self.read(24, 9)
        self.turn(1, (0, 0, 4 * M, 2 * M))
        self.read(0, 21)
        # (3 * 9 + 6 * 12) / (3 ** 2 + 6 ** 2) = 2.2 points a million
        self.assertEqual(self.week_meters(TABLES)["acme"]["Max"], {
            "points": 21, "counted": 0.942857,
            "tokens": {"anvil-1": {"output": 3 * M, "other": 6 * M}},
            "rates": {"anvil-1": {"output": 2.2, "other": 2.2}}})

    def test_one_model_with_no_output_makes_the_whole_plan_use_daily_totals(self):
        self.read(96, 0)
        self.turn(73, (0, 0, 0, M))
        self.read(72, 10)
        self.turn(49, (0, 0, M, 0))
        self.read(48, 12)
        self.turn(25, (M, 0, 0, 0), model="anvil-2")
        self.read(24, 15)
        self.turn(1, (1, 2, 3, 4), model="anvil-3")
        answer = self.answer(TABLES)
        self.assertEqual(answer["week_meters"]["acme"]["Max"]["rates"], {
            "anvil-1": {"output": 6, "other": 6}, "anvil-2": {"output": 3, "other": 3}})
        self.assertEqual(answer["runs"]["usage"]["executor"],
                         {"points": {"acme": {"Max": 15}}, "unrated": 10})


if __name__ == "__main__":
    unittest.main()
