"""A model's rate follows what its provider charges now: in the fit behind `ak models --json`'s
`rates`, a day counts half as much as one seven days later, in whole weeks before the plan's own
newest day with a token.  `counted` still sums every day alike.

Black-box, with tests/test_key_models_json_week_meters.py's Home.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_week_meters import WeekMeters


class ARecentDayCountsMoreInARate(WeekMeters):
    def day(self, ago, points, tokens=100_000, **login):
        """A day of the login ending `ago` days before THEN, in a week of its own readings, which
        name no reset: some are read after the one `read` gives."""
        login["resets_at"] = None
        self.read(24 * ago + 2, 0, **login)
        if tokens:
            self.seat(24 * ago + 1, tokens, account=login.get("account", "default"))
        self.read(24 * ago, points, **login)

    def test_a_rate_that_halved_three_weeks_ago_is_nearer_the_new_one(self):
        # a week at 200 points per million tokens, then three at 100: the weeks weigh 1/8, 1/4,
        # 1/2 and 1, so the rate is (200/8 + 100 * 7/4) / (15/8), where the plain average is 125
        for ago in range(-7, 21):
            self.day(ago, 20 if ago >= 14 else 10)
        found = self.week_meters()["acme"]["Max"]
        self.assertEqual(found["rates"], {"anvil-1": 106.667})
        # 2.8M tokens at that rate over the 350 points risen, every day alike
        self.assertEqual(found["counted"], 0.853333)

    def test_a_plan_s_weeks_count_back_from_its_own_newest_day_with_a_token(self):
        # six days apart, so in one week and alike, whatever ran on another plan or rose
        # without a token three days later
        paused = {"account": "second", "plan": "Pro"}
        self.day(16, 20, **paused)
        self.day(10, 10, **paused)
        self.day(7, 50, tokens=0, **paused)
        self.day(7, 10)
        found = self.week_meters()["acme"]
        self.assertEqual({plan: meter["rates"] for plan, meter in found.items()},
                         {"Pro": {"anvil-1": 150}, "Max": {"anvil-1": 100}})


if __name__ == "__main__":
    unittest.main()
