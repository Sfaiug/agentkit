"""A weekly meter that wobbles counts only what it rises past its week's high, while steps that
rise nothing keep their tokens on their day.  A new week begins at a reading whose usable
`resets_at` is over two hours later than the week's, that reads over 5 points under the week's
high or that names another plan; a reading whose usable `resets_at` had passed as it was read,
or is over two hours before the week's and of its plan, is a late echo (no reading at all) unless
that week is read again over two hours later, no other week or plan read between; one
with no usable `resets_at` changes no week by it.

Black-box: tests/test_key_models_json_week_meters.py's `WeekMeters` (`ak models --json`)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_week_meters import DAY, HOUR, THEN, WeekMeters


class AWobblingMeterCountsOnlyNewHighs(WeekMeters):
    def test_wobble_counts_only_new_highs_and_keeps_tokens_of_steps_that_rise_nothing(self):
        # 40 -> 40.6 (+0.6) -> 40.1 (0) -> 40.5 (0) -> 40.6 (0) -> 40.7 (+0.1): 0.7 in all,
        # and every step's tokens count on its day, including falling and sub-high steps.
        for ago, used in ((50, 40), (48, 40.6), (46, 40.1), (44, 40.5), (42, 40.6), (40, 40.7)):
            self.read(ago, used)
        for ago in (49, 47, 45, 43, 41):
            self.seat(ago, 200_000)
        # Across UTC days on second: day 1 rises 40 -> 40.6; day 2 dips to 40.1 with tokens and
        # passes high to 40.7 with tokens -> 0.1 on day 2, high carried across days.
        self.read(50, 40, plan="Pro", account="second")
        self.seat(49, 100_000, model="anvil-1", account="second")
        self.read(48, 40.6, plan="Pro", account="second")
        self.seat(27, 100_000, model="anvil-2", account="second")
        self.read(26, 40.1, plan="Pro", account="second")
        self.seat(25, 100_000, model="anvil-2", account="second")
        self.read(24, 40.7, plan="Pro", account="second")
        found = self.week_meters()["acme"]
        self.assertEqual(found["Max"]["points"], 0.7)
        self.assertEqual(found["Max"]["tokens"], {
            "anvil-1": {"input": 1_000_000, "cache_write": 0, "cache_read": 0, "output": 0}})
        self.assertEqual(found["Max"]["rates"], {"anvil-1": 0.7})
        self.assertEqual(found["Pro"]["points"], 0.7)
        self.assertEqual(found["Pro"]["tokens"], {
            "anvil-1": {"input": 100_000, "cache_write": 0, "cache_read": 0, "output": 0},
            "anvil-2": {"input": 200_000, "cache_write": 0, "cache_read": 0, "output": 0}})
        self.assertEqual(found["Pro"]["rates"], {"anvil-1": 6, "anvil-2": 0.5})

    def test_new_week_by_resets_at_shift_or_drop_over_five_and_exact_boundaries(self):
        t0 = THEN + DAY
        # +2 hours exactly stays in the same week; +2 hours + 1 second starts a new week even
        # when `used` rises (12 -> 20), dropping that step's points and tokens.
        self.read(60, 10, resets_at=t0)
        self.seat(55, 100, model="anvil-1")
        self.read(50, 12, resets_at=t0 + 2 * HOUR)
        self.seat(45, 200, model="anvil-1")
        self.read(40, 20, resets_at=t0 + 2 * HOUR + 1)
        self.seat(35, 300, model="anvil-1")
        self.read(30, 25, resets_at=t0 + 2 * HOUR + 1)
        # Drop of exactly 5 under week's high stays a wobble (keeps tokens, high stays 40); a
        # further dip to 34.9 is 5.1 under high 40 and starts a new week (drops step + tokens).
        self.read(70, 40, plan="Pro", account="second", resets_at=t0)
        self.seat(65, 1_000, model="anvil-1", account="second")
        self.read(60, 35, plan="Pro", account="second", resets_at=t0)
        self.seat(55, 2_000, model="anvil-1", account="second")
        self.read(50, 34.9, plan="Pro", account="second", resets_at=t0)
        self.seat(45, 4_000, model="anvil-1", account="second")
        self.read(40, 36.9, plan="Pro", account="second", resets_at=t0)
        found = self.week_meters()["acme"]
        self.assertEqual(found["Max"]["points"], 7)
        self.assertEqual(found["Max"]["tokens"], {
            "anvil-1": {"input": 400, "cache_write": 0, "cache_read": 0, "output": 0}})
        self.assertEqual(found["Pro"]["points"], 2)
        self.assertEqual(found["Pro"]["tokens"], {
            "anvil-1": {"input": 5_000, "cache_write": 0, "cache_read": 0, "output": 0}})

    def test_late_echo_is_no_reading_at_all_and_boundary_at_two_hours_stays(self):
        t1, t2 = THEN + DAY, THEN + 8 * DAY
        self.read(70, 80, resets_at=t1)
        self.read(60, 10, resets_at=t2)                          # new week (high=10, reset=t2)
        self.seat(58, 1_000)
        self.read(56, 95, plan=None, resets_at=t1)               # late echo: ignored whole
        self.read(54, 0, resets_at=t2 - 2 * HOUR - 1)            # >2h before t2: ignored, no reset
        self.seat(52, 2_000)
        self.read(50, 12, resets_at=t2 - 2 * HOUR)               # exactly 2h before t2: kept (+2)
        self.seat(45, 4_000)
        self.read(40, 15, resets_at=t2)                          # +3
        # an echo that another plan follows, its week ending sooner too, is one all the same
        for ago, used, plan, ends in ((60, 10, "Pro", t2), (59, 95, "Pro", t1),
                                      (58, 25, "Pro", None), (55, 0, "Free", t2 - 2 * DAY)):
            self.read(ago, used, plan, account="second", resets_at=ends)
        plans = self.week_meters()["acme"]
        self.assertEqual(plans["Pro"]["points"], 15)
        found = plans["Max"]
        self.assertEqual(found["points"], 5)
        self.assertEqual(found["tokens"], {
            "anvil-1": {"input": 7_000, "cache_write": 0, "cache_read": 0, "output": 0}})

    def test_a_plan_that_comes_back_counts_at_once_though_its_week_ends_sooner(self):
        for ago, used, plan, ends in (
                (90, 10, "Max", -3), (80, 20, "Max", -3), (70, 30, "Free", 9),
                (68, 90, "Max", -3), (60, 45, "Free", 9),       # an echo past its own reset
                (50, 0, "Max", 8), (40, 20, "Max", 8),          # back, its reset before Free's
                (30, 25, None, 8), (20, 45, "Max", 8),
                (15, 95, "Max", 3)):                            # a late echo of its own plan
            self.read(ago, used, plan, resets_at=THEN + ends * DAY)
        for n, ago in enumerate((85, 75, 65, 55, 45, 35, 25, 10)):
            self.seat(ago, 2 ** n * 1_000)
        # Back with no reset yet, then an echo past its own.
        for ago, used, plan, ends in (
                (60, 90, "Pro", -3), (50, 10, "Flat", 9), (40, 11, "Pro", None),
                (30, 90, "Pro", -3), (20, 15, "Pro", 8)):
            self.read(ago, used, plan, account="second", resets_at=ends and THEN + ends * DAY)
        for ago, tokens in ((35, 1_000), (25, 2_000)):
            self.seat(ago, tokens, account="second")
        found = self.week_meters()["acme"]
        self.assertEqual({plan: (kept["points"], kept["tokens"]["anvil-1"]["input"])
                          for plan, kept in found.items()},
                         {"Max": (30, 17_000), "Free": (15, 4_000), "Pro": (4, 3_000)})

    def test_unusable_resets_at_changes_no_week_and_plan_or_nameless_rules_hold(self):
        t1, t2 = THEN + DAY, THEN + 8 * DAY
        # First reading has no usable resets_at; second adopts t1; later unusable values neither
        # start a new week nor erase t1 (so t2 still starts one and t1 after t2 is a late echo).
        self.read(90, 10, resets_at=None)
        self.seat(85, 100)
        self.read(80, 12, resets_at=t1)                          # adopts t1 (+2)
        self.seat(75, 200)
        self.read(70, 11.5, resets_at=0)                         # unusable: wobble (0, keeps 200)
        self.seat(65, 300)
        self.read(60, 13, resets_at="bad")                       # unusable: passes 12 (+1, keeps 300)
        self.seat(55, 400)
        self.read(50, 14, resets_at=t2)                          # t2 > t1 + 2h: new week (drops 400)
        self.read(45, 90, resets_at=t1)                          # late echo: dropped
        self.seat(42, 500)
        self.read(40, 16, resets_at=-5)                          # unusable: +2, keeps 500
        # Drop > 5 with unusable resets_at still starts a new week, and the next reading adopts t2.
        self.seat(35, 600)
        self.read(30, 5, resets_at=None)                         # 16 - 5 > 5: new week (drops 600)
        self.seat(25, 700)
        self.read(20, 8, resets_at=t2 + 7 * DAY)                 # new week adopts reset (+3, keeps 700)
        # Plan mismatch updates high without counting; nameless row keeps points, drops tokens.
        self.read(60, 10, plan="Pro", account="second", resets_at=t1)
        self.read(50, 20, plan="Flat", account="second", resets_at=t1)
        self.seat(45, 900, model="anvil-1", account="second")
        self.seat(44, 1, model=None, account="second")
        self.read(40, 23, plan="Flat", account="second", resets_at=t1)
        found = self.week_meters()["acme"]
        self.assertEqual(found["Max"]["points"], 8)
        self.assertEqual(found["Max"]["tokens"], {
            "anvil-1": {"input": 1_800, "cache_write": 0, "cache_read": 0, "output": 0}})
        self.assertEqual(found["Flat"]["points"], 3)
        self.assertEqual(found["Flat"]["tokens"], {})


if __name__ == "__main__":
    unittest.main()
