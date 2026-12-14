"""A login of a configured provider the usage cache names no shared week for, as one it cannot
read now or one config.toml no longer lists, takes the one meter of its probe readings in the
window no model's own cap whose every reading there spans a week: its steps count in `week_meters`
and its turns take their rates in `runs`' `usage`.  Two such meters, or none, name none.
Black-box through `ak models --json`, with tests/test_key_models_json_run_usage.py's Home."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_run_usage as run_usage
from fixtures import akconfig
from test_key_models_json_week_meters import DAY, HOUR, LOGINS, NOW, WeekMeters

UNREAD = {"meters": [], "error": "unknown: 429 Too Many Requests"}


class ALoginThatCannotBeReadNowKeepsItsWeeks(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn

    def setUp(self):
        super().setUp()
        akconfig.write(self.home, {"anvil": {"harness": "echo", "provider": "acme",
                                             "meter": "weekly_anvil"},
                                   "bolt": {"harness": "chime", "provider": "brine"}},
                       providers={provider: {"mode": "subscription", "accounts": accounts}
                                  for provider, accounts in LOGINS.items()})
        week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
            "acme": {"accounts": {"default": {"meters": [week]}, "second": UNREAD}},
            "brine": {"accounts": {"default": UNREAD}}}})

    def second(self, *windows):
        """acme's second: `weekly` and anvil's cap at 0 and 5 around 50,000 tokens, and
        `weekly_other` read over each of `windows`."""
        for ago, used in ((50, 0), (40, 5)):
            self.read(ago, used, account="second")
            self.read(ago, used, account="second", meter="weekly_anvil")
        self.turn(45, (50_000, 0, 0, 0), account="second")
        for ago, window in zip((50, 40), windows):
            self.read(ago, 0, account="second", meter="weekly_other", window=window)

    def answer(self):
        """Each plan's points in `week_meters`, and `runs`' `usage`."""
        found = super().answer(run_usage.TABLES)
        return ({provider: {plan: week["points"] for plan, week in plans.items()}
                 for provider, plans in found["week_meters"].items()}, found["runs"]["usage"])

    def test_its_steps_count_and_its_turns_take_their_rates(self):
        self.second()
        # brine's only login: 10 points for 100,000 tokens
        self.read(50, 0, plan="Plus", provider="brine")
        self.turn(45, (100_000, 0, 0, 0), model="bolt-1", harness="chime", role="reviewer")
        self.read(40, 10, plan="Plus", provider="brine")
        # a login acme no longer lists, of a week no login names now: 20 points for 100,000 tokens
        self.read(50, 0, plan="Pro", account="removed", meter="weekly_old")
        self.turn(45, (100_000, 0, 0, 0), account="removed", run_id="fix-docs")
        self.read(40, 20, plan="Pro", account="removed", meter="weekly_old")
        for ago, used in ((50, 0), (40, 10)):               # a provider no longer configured
            self.read(ago, used, plan="Old", provider="gone")
        self.assertEqual(self.answer(), ({"acme": {"Max": 5, "Pro": 20}, "brine": {"Plus": 10}}, {
            "executor": {"points": {"acme": {"Max": 5, "Pro": 20}}, "unrated": 0},
            "reviewer": {"points": {"brine": {"Plus": 10}}, "unrated": 0},
            "orchestrator": {"points": {}, "unrated": 0}}))

    def test_a_login_whose_readings_hold_two_weeks_names_none(self):
        self.second(7 * DAY, 7 * DAY)
        self.assertEqual(self.answer(), (
            {}, {**run_usage.EMPTY, "executor": {"points": {}, "unrated": 50_000}}))

    def test_a_meter_one_of_whose_readings_spans_five_hours_is_no_week(self):
        self.second(7 * DAY, 5 * HOUR)
        self.assertEqual(self.answer(), ({"acme": {"Max": 5}}, {
            **run_usage.EMPTY, "executor": {"points": {"acme": {"Max": 5}}, "unrated": 0}}))


if __name__ == "__main__":
    unittest.main()
