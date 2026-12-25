"""Each model of a plan takes one rate, in points per million input tokens, with cache writes
weighed at 1.25, cache reads at 0.05 and output tokens at 5.  A row whose harness told no kinds
counts all its tokens as input.  A plan whose days cannot tell its models apart has no rates.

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


class AModelsTokensTakeOneRate(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn

    def seat(self, ago, tokens, counts=(None,) * 4, **kw):
        run_usage.ModelsJsonRunUsage.seat(self, ago, tokens, **kw)
        self.rows["seat_usage"][-1] += counts

    def test_output_and_cache_read_days_at_their_weights_give_one_rate_and_value_runs(self):
        # 1M output (weight 5 -> 5M equiv) rises 50; 20M cache reads (weight 0.05 -> 1M equiv)
        # rises 10: both fit one rate of 10 points per million input tokens exactly.
        self.read(72, 0)
        self.seat(49, M, (0, 0, 0, M))
        self.read(48, 50)
        self.seat(25, 20 * M, (0, 0, 20 * M, 0))
        self.read(24, 60)
        self.turn(20, (M, 0, 0, 0), run_id="fix-in", role="executor")          # 10 pts
        self.turn(19, (0, 4 * M, 0, 0), run_id="fix-cw", role="executor")      # 50 pts
        self.turn(18, (0, 0, 20 * M, 0), run_id="fix-cr", role="reviewer")     # 10 pts
        self.turn(17, (0, 0, 0, M), run_id="fix-out", role="reviewer")         # 50 pts
        self.seat(16, M)                                                       # no kinds -> 10 pts
        answer = self.answer(TABLES)
        self.assertEqual(answer["week_meters"]["acme"]["Max"], {
            "points": 60, "counted": 1,
            "tokens": {"anvil-1": {"input": 0, "cache_write": 0, "cache_read": 20 * M, "output": M}},
            "rates": {"anvil-1": 10}})
        self.assertEqual(answer["runs"]["usage"], {
            "executor": {"points": {"acme": {"Max": 60}}, "unrated": 0},
            "reviewer": {"points": {"acme": {"Max": 60}}, "unrated": 0},
            "orchestrator": {"points": {"acme": {"Max": 70}}, "unrated": 0}})

    def test_four_kinds_and_rows_without_kinds_weigh_exactly_across_turns_and_seats(self):
        # Turn: 1M input (1) + 4M cache write (5) + 20M cache read (1) + 1M output (5) = 12M equiv.
        # Seats: 2M with no kinds (2) + 1M with all zeros (1) + 3M with counts over total (3)
        # = 6M input equiv.  18M equiv rising 36 points -> exact rate 2 points/M input.
        self.read(72, 0)
        self.turn(49, (M, 4 * M, 20 * M, M))
        self.seat(48.5, 2 * M)
        self.read(48, 28)
        self.seat(25, M, (0, 0, 0, 0))
        self.seat(24.5, 3 * M, (M, 0, 20 * M, 0))
        self.read(24, 36)
        self.assertEqual(self.week_meters(TABLES)["acme"]["Max"], {
            "points": 36, "counted": 1,
            "tokens": {"anvil-1": {"input": 7 * M, "cache_write": 4 * M,
                                   "cache_read": 20 * M, "output": M}},
            "rates": {"anvil-1": 2}})

    def test_two_models_get_one_rate_each_and_linearly_dependent_days_give_no_rates(self):
        # Max: two days tell anvil-1 (output only, rate 20) and anvil-2 (cache write only, rate 4)
        # apart; anvil-3 ran after and stays unrated at its raw token count.
        self.read(72, 0)
        self.turn(49, (0, 0, 0, M), model="anvil-1")            # 5M equiv -> 100 pts (rate 20)
        self.read(48, 100)
        self.read(72, 0, account="second")
        self.turn(49, (0, 4 * M, 0, 0), model="anvil-2", account="second")  # 5M equiv -> 20 (rate 4)
        self.read(48, 20, account="second")
        self.turn(1, (1, 2, 3, 4), model="anvil-3")
        # brine/Plus: raw totals differ (1M vs 1M, then 1M vs 4M) while weighed totals are equal
        # both days (1M vs 1M, then 5M vs 5M): dependent with no second fit on raw totals, so
        # rates is {}.
        self.read(72, 0, plan="Plus", provider="brine")
        self.turn(49, (M, 0, 0, 0), model="bolt-1", harness="chime")
        self.turn(49, (M, 0, 0, 0), model="bolt-2", harness="chime")
        self.read(48, 10, plan="Plus", provider="brine")
        self.turn(25, (0, 0, 0, M), model="bolt-1", harness="chime")
        self.turn(25, (0, 4 * M, 0, 0), model="bolt-2", harness="chime")
        self.read(24, 60, plan="Plus", provider="brine")
        answer = self.answer(TABLES)
        self.assertEqual(answer["week_meters"]["acme"]["Max"]["rates"],
                         {"anvil-1": 20, "anvil-2": 4})
        self.assertEqual(answer["week_meters"]["brine"]["Plus"]["rates"], {})
        self.assertIsNone(answer["week_meters"]["brine"]["Plus"]["counted"])
        self.assertEqual(answer["runs"]["usage"]["executor"],
                         {"points": {"acme": {"Max": 120}}, "unrated": 10 + 7 * M})


if __name__ == "__main__":
    unittest.main()
