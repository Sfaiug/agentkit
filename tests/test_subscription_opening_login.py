"""A new seat opens on a readable spare, not on a home whose refresh failed and left no window
to trust for its model; a home read again has its seats back."""

from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import orch, usage

NOW = 1_800_000_000


def meter(used, name="weekly_all", window=604800, resets=NOW + 86400, **extra):
    return {**usage._normalized({"name": name, "used": used, "window_secs": window,
                                 "resets_at": resets}, NOW), **extra}


def failed(cached, code=429, at=NOW - 60):
    """`cached` as a refresh the usage endpoint answered HTTP `code` at `at` leaves it."""
    return usage._kept(cached, {"meters": [], "error": f"unknown: HTTP {code} from usage"}, at)


class OpeningLogin(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(time, "time", return_value=NOW))
        self.cfg["providers"]["anthropic"].update(accounts=["home", "spare"], seat_account="home")

    def order(self, readings, model="opus"):
        return orch.account_order(self.cfg, model, readings)

    def opens(self, readings, signed_in=None, model="opus"):
        signed_in = readings if signed_in is None else signed_in
        plugin = SimpleNamespace(seat_auth=lambda account, *_a: (account in signed_in, "fixture"))
        with patch.object(orch, "harness_plugin", return_value=plugin):
            return orch.opening_account(self.cfg, model, {"anthropic": {"accounts": readings}},
                                        False)

    def test_a_home_refreshed_to_an_error_and_no_meter_opens_a_new_seat_on_the_spare(self):
        spare = {"meters": [meter(20)]}
        for code in (429, 403):
            with self.subTest(code):
                home = {**failed({}, code), "exhausted_until": NOW - 10}   # its refusal is over
                readings = {"home": home, "spare": spare}
                self.assertEqual(self.order(readings), ["spare", "home"])
                self.assertEqual(self.opens(readings), "spare")
                # the spare signed out: home is the login there is
                self.assertEqual(self.opens(readings, signed_in={"home"}), "home")
        # read again, with less room than the spare and a logged_in no probe has asked since
        back = {**usage._kept(home, {"meters": [meter(60)], "error": None}, NOW),
                "logged_in": False}
        readings = {"home": back, "spare": spare}
        self.assertEqual(self.order(readings), ["home", "spare"])
        self.assertEqual(self.opens(readings), "home")

    def test_only_a_failure_without_a_trusted_window_for_the_model_gives_up_home(self):
        week, fable_cap = {"meters": [meter(30)]}, meter(30, "weekly_scoped", scope="Fable")
        cases = {
            "a 429 with no meter": (failed({}), True),
            "a none kept beside a 429": (failed({"none": True, "none_reason": "no meter"}), True),
            "a week past its trust": (failed(week, at=NOW - usage.PROBE_TRUSTED_FOR - 1), True),
            "a week rolled over since": (failed({"meters": [meter(30, resets=NOW - 1)]}), True),
            "only another model's cap": (failed({"meters": [fable_cap]}), True),
            "a 429 on a week still trusted": (failed(week), False),
            "a 429 beside a current 5h window": (failed({"meters": [
                meter(30, "session", usage.SESSION_SECS, NOW + 3600)]}), False),
            "a warning about another cap": (
                {**week, "error": "unknown: claude reported a meter without a name"}, False),
            "an untouched login": ({}, False),
            "a meterless answer": ({"none": True, "none_reason": "no meter"}, False),
        }
        spare = {"meters": [meter(20)]}
        for label, (home, blind) in cases.items():
            with self.subTest(label):
                self.assertIs(usage.failed_without_window(self.cfg, "opus", home, NOW), blind)
                readings = {"home": home, "spare": spare}
                order = ["spare", "home"] if blind else ["home", "spare"]
                self.assertEqual(self.order(readings), order)
                self.assertEqual(self.opens(readings), order[0])
        # Fable's own cap is a window of Fable's: its seat stays home
        readings = {"home": cases["only another model's cap"][0], "spare": spare}
        self.assertFalse(usage.failed_without_window(self.cfg, "fable", readings["home"], NOW))
        self.assertEqual(self.opens(readings, model="fable"), "home")

    def test_home_still_leads_unread_logins_and_low_and_credits_still_trail(self):
        self.cfg["providers"]["anthropic"]["accounts"] = ["alpha", "home", "spare"]
        blind, room = failed({}), {"meters": [meter(20)]}
        stale_low = failed({"meters": [meter(99)]}, at=NOW - usage.PROBE_TRUSTED_FOR - 1)
        for readings, order, signed_in, opened in (
                # no login read: home still leads, a readable spare signed out opens none
                ({"alpha": blind, "home": blind, "spare": room},
                 ["spare", "home", "alpha"], {"alpha", "home"}, "home"),
                # of two unread, the one last read running low comes last
                ({"alpha": stale_low, "home": room, "spare": blind},
                 ["home", "spare", "alpha"], {"alpha", "spare"}, "spare"),
                # running low and on credits rank after an unread home, as after any with room
                ({"alpha": {"meters": [meter(98)]}, "home": blind,
                  "spare": {"meters": [meter(100)], "credits": 12}},
                 ["home", "alpha", "spare"], None, "home")):
            with self.subTest(order):
                self.assertEqual(self.order(readings), order)
                self.assertEqual(self.opens(readings, signed_in), opened)


if __name__ == "__main__":
    unittest.main()
