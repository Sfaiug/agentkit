"""A worker turn, and a seat that opens or moves, starts on a subscription not running low: one
begun with a few percent of a 5h window left was cut off while another had room."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_account as base
from agentkit import config, orch, usage


class StartsOffLow(unittest.TestCase):
    setUp, tmux, type_into, meters = (base.SeatAccount.setUp, base.SeatAccount.tmux,
                                      base.SeatAccount.type_into, base.SeatAccount.meters)

    def picks(self, first, second, gone=2, scoped=0):
        """(a worker turn's account, the order a seat opens or moves in), each subscription's 5h
        window `first` or `second`% used `gone` hours in, the second's Fable week `scoped`%;
        a `second` of None is a reading that failed."""
        def reading(used, scoped=0):
            if used is None:
                return {"provider": "anthropic", "meters": [], "error": "unknown: usage exited 1"}
            meters = ({"name": "session", "used": used, "window_secs": usage.SESSION_SECS,
                       "resets_at": self.now + usage.SESSION_SECS - gone * 3600},
                      {"name": "weekly_scoped", "used": scoped, "window_secs": 604800,
                       "resets_at": self.now + 3 * 86400})
            return {"provider": "anthropic",
                    "meters": [usage._normalized(meter, self.now) for meter in meters]}
        accounts = {"default": reading(first), "second": reading(second, scoped)}
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": self.now, "providers": {
            "anthropic": {**accounts["default"], "accounts": accounts}}}))
        readings = usage.collect(self.cfg)["anthropic"]["accounts"]
        return (usage.account(self.cfg, "anthropic", model="opus")[0],
                orch.account_order(self.cfg, "opus", readings))

    def test_a_subscription_running_low_is_taken_after_every_one_that_is_not(self):
        # 90% in two hours: the quarter hour until the next reading eats the rest
        self.assertEqual(self.picks(90, 10), ("second", ["second", "default"]))
        self.assertEqual(self.picks(90, 10, gone=4.5), ("second", ["default", "second"]))
        self.assertEqual(self.picks(10, 97), ("default", ["default", "second"]))
        # Fable's own week running low on the spare is not Opus's
        self.assertEqual(self.picks(10, 10, scoped=97), ("second", ["default", "second"]))
        # one ak cannot read may be logged out: a worker takes the one running low first
        self.assertEqual(self.picks(97, None)[0], "default")

    def test_pick_order_reads_the_login_the_worker_uses(self):
        # default at 40% and spare at 97%: the provider summary names the spare, yet a worker
        # runs on default, so pick_order does not demote opus behind a healthy peer
        self.picks(40, 97)
        readings = usage.collect(self.cfg)
        readings["openai"] = {"provider": "openai", "resets": 0, "error": None, "meters": [
            usage._normalized({"name": "weekly", "used": 40, "window_secs": 604800,
                               "resets_at": self.now + 3 * 86400}, self.now)]}
        self.assertEqual(usage.account(self.cfg, "anthropic", model="opus"), ("default", True))
        self.assertFalse(usage.model_low(self.cfg, "opus", readings))
        self.assertEqual(usage.pick_order(self.cfg, readings, ["opus", "astra"], quiet=True, draw=""),
                         ["opus", "astra"])
        # with both logins low, opus stands behind astra
        self.picks(97, 97)
        readings = usage.collect(self.cfg)
        readings["openai"] = {"provider": "openai", "resets": 0, "error": None, "meters": [
            usage._normalized({"name": "weekly", "used": 40, "window_secs": 604800,
                               "resets_at": self.now + 3 * 86400}, self.now)]}
        self.assertTrue(usage.model_low(self.cfg, "opus", readings))
        self.assertEqual(usage.pick_order(self.cfg, readings, ["opus", "astra"], quiet=True, draw=""),
                         ["astra", "opus"])

    def test_among_low_models_pick_order_puts_more_left_first_without_changing_login_choice(self):
        # running_low returns 0 when not low, higher the less left, capped at 0% left
        week = lambda used: {"name": "weekly", "used": used, "window_secs": 604800,
                             "resets_at": self.now + 3 * 86400}
        self.assertEqual(usage.running_low([week(90)], 60), 0)
        self.assertLess(usage.running_low([week(96)], 60), usage.running_low([week(99)], 60))
        self.assertLess(usage.running_low([week(99)], 60), usage.running_low([week(100)], 60))
        self.assertEqual(usage.running_low([week(100)], 60), usage.running_low([week(102)], 60))
        # tightest gating meter sets what a model has left
        self.assertEqual(usage.running_low([week(40), {**week(99), "name": "session"}], 60),
                         usage.running_low([week(99)], 60))

        draws = ("20261125-1000-acme-retry", "20261125-1001-acme-retry")
        def order(opus_used, astra_used, *, credits=0, opus_session=None):
            opus_meters = [usage._normalized(week(opus_used), self.now)]
            if opus_session is not None:
                opus_meters.append(usage._normalized(
                    {"name": "session", "used": opus_session, "window_secs": usage.SESSION_SECS,
                     "resets_at": self.now + usage.SESSION_SECS - 3600}, self.now))
            readings = {
                "anthropic": {"provider": "anthropic", "resets": 0, "error": None,
                              "credits": credits, "meters": opus_meters},
                "openai": {"provider": "openai", "resets": 0, "error": None, "credits": credits,
                           "meters": [usage._normalized(week(astra_used), self.now)]},
            }
            return [usage.pick_order(self.cfg, readings, ["opus", "astra"], quiet=True, draw=d)
                    for d in draws]

        # both low, different left: more left wins under both draws
        self.assertEqual(order(99, 96), [["astra", "opus"], ["astra", "opus"]])
        self.assertEqual(order(40, 96, opus_session=99), [["astra", "opus"], ["astra", "opus"]])
        # tied low (1% each), tied at/past 100% on credits, or neither low: draw orders them
        self.assertEqual({tuple(o) for o in order(99, 99)},
                         {("opus", "astra"), ("astra", "opus")})
        self.assertEqual({tuple(o) for o in order(100, 102, credits=12)},
                         {("opus", "astra"), ("astra", "opus")})
        self.assertEqual({tuple(o) for o in order(40, 90)},
                         {("opus", "astra"), ("astra", "opus")})

        # login choice still reads model_low only as low or not: spare at 99% beats default at 96%
        # for a worker turn, and seat order still follows weekly budget rather than how low
        def login(session_used, weekly_used):
            return {"provider": "anthropic", "meters": [
                usage._normalized({"name": "session", "used": session_used,
                                   "window_secs": usage.SESSION_SECS,
                                   "resets_at": self.now + usage.SESSION_SECS - 3600}, self.now),
                usage._normalized(week(weekly_used), self.now),
            ]}
        accounts = {"default": login(96, 80), "second": login(99, 20)}
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": self.now, "providers": {
            "anthropic": {**accounts["default"], "accounts": accounts}}}))
        collected = usage.collect(self.cfg)["anthropic"]["accounts"]
        self.assertEqual(usage.account(self.cfg, "anthropic", model="opus")[0], "second")
        self.assertEqual(orch.account_order(self.cfg, "opus", collected), ["second", "default"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
