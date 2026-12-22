"""Money and `ak models --json` compare each plan's fitted points with its meter rise, whole: a
step holding a row of no model is in the rise, though no rate counts it or is fitted from it."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import LOGINS, NOW, WeekMeters
import test_key_money_lists_a_past_plan as money


class MoneyCountsMeters(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn
    enter_money = money.MoneyListsAPastPlan.enter_money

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

    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_a_plan_whose_meter_rose_says_its_share_or_none_after_its_price(self):
        paid = {"EUR": {"acme": {"max": 180}}}
        akconfig.write(self.home, {"anvil": {"harness": "echo", "provider": "acme"}},
                       providers={provider: {"mode": "subscription", "accounts": accounts}
                                  for provider, accounts in LOGINS.items()},
                       settings={"money": {"currency": "EUR", "paid": paid}})
        self.home.write(".agentkit/state/logins.json", {"acme": {
            account: {"email": None, "ends": None, "plan": plan, "checked_at": NOW}
            for account, plan in (("default", "max"), ("second", "flat"))},
            "brine": {"default": {"email": None, "ends": None, "plan": "Plus", "checked_at": NOW}}})
        self.meters()
        self.enter_money("Anvil")
        self.term.wait(money.page(
            ("Currency", "€ euros"),
            ("VAT", "none"),
            ("Acme · max", "€180 a month · your price · counts 60% of its meter"),
            ("Acme · flat", "no price in euros"),
            ("Brine · Plus", "no price in euros · counts none of its meter"),
            ("Acme · past", "no price in euros · no login now · counts none of its meter"),
            ("In all", "€180 a month · 2 logins not counted")))
        # A redraw reads prices again but keeps the comparison the page opened with.
        (self.home.path / ".agentkit/history.db").unlink()
        self.term.keys("Space")
        self.term.wait(money.shows(r"  Acme · max +no price in US dollars · counts 60% of its meter"))


if __name__ == "__main__":
    unittest.main()
