"""`ak models --json` compares each plan's fitted points with its meter rise, whole: a
step holding a row of no model is in the rise, though no rate counts it or is fitted from it."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters


class CountsMeters(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn

    def meters(self):
        # Two days, 50 and 150 points (a reset on the second), two and one million tokens.
        # The second rose 50 more after another reset, around a row of no model: the fitted 50
        # points a million counts 150 of 250, where a rate fitted from that rise too is 60.
        for ago, used in ((72, 0), (48, 50), (27, 100), (26, 0), (24, 100), (23, 0), (22, 50)):
            self.read(ago, used, plan="max")
        self.turn(49, (2_000_000, 0, 0, 0))
        self.turn(25, (1_000_000, 0, 0, 0))
        self.turn(22.5, (1_000_000, 0, 0, 0), model=None)
        self.read(48, 10, plan="flat", account="second")
        self.turn(25, (1_000_000, 0, 0, 0), account="second")
        self.read(24, 10, plan="flat", account="second")
        self.read(96, 0, plan="past")
        self.turn(95.5, (1_000_000, 0, 0, 0), model=None)
        self.read(95, 10, plan="past")     # a rise but no rates: its one row names no model
        for ago, used in ((50, 30), (40, 32)):     # and readings that name no plan
            self.read(ago, used, plan=None, provider="brine")
        return self.week_meters(run_usage.TABLES)["acme"]

    def test_share_of_the_whole_rise_or_null_without_a_rise_or_rates(self):
        plans = self.meters()
        self.assertEqual(plans["max"]["points"], 250)
        self.assertEqual(plans["max"]["counted"], 0.6)
        self.assertIsNone(plans["flat"]["counted"])
        self.assertIsNone(plans["past"]["counted"])



if __name__ == "__main__":
    unittest.main()
