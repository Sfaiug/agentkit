"""A readable spare ranks, and a new seat opens, before a home whose refresh failed and left no
window to trust for its model; a home read again leads again."""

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

    def opens(self, readings, signed_in, model="opus"):
        plugin = SimpleNamespace(seat_auth=lambda account, *_a: (account in signed_in, "fixture"))
        with patch.object(orch, "harness_plugin", return_value=plugin):
            return orch.opening_account(self.cfg, model, {"anthropic": {"accounts": readings}},
                                        False)

    def tries(self, readings, model="opus"):
        """The logins a new seat of `model` opens on, in order: each with those before it
        signed out."""
        tried = []
        while len(tried) < len(readings):
            tried.append(self.opens(readings, set(readings) - set(tried), model))
        return tried

    def test_a_home_refreshed_to_an_error_and_no_meter_ranks_after_the_spare(self):
        spare = {"meters": [meter(20)]}
        for code in (429, 403):
            with self.subTest(code):
                home = {**failed({}, code), "exhausted_until": NOW - 10}   # its refusal is over
                readings = {"home": home, "spare": spare}
                self.assertEqual(self.tries(readings), ["spare", "home"])
                self.assertEqual(orch.account_order(self.cfg, "opus", readings), ["spare", "home"])
                # a seat already open there keeps its order: moving one is not this step's
                self.assertEqual(orch.account_order(self.cfg, "opus", readings, "home"),
                                 ["home", "spare"])
        # read again, with less room than the spare and a logged_in no probe has asked since
        back = {**usage._kept(home, {"meters": [meter(60)], "error": None}, NOW),
                "logged_in": False}
        self.assertEqual(self.tries({"home": back, "spare": spare}), ["home", "spare"])
        self.assertEqual(orch.account_order(self.cfg, "opus", {"home": back, "spare": spare}),
                         ["home", "spare"])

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
                self.assertEqual(self.tries({"home": home, "spare": spare}),
                                 ["spare", "home"] if blind else ["home", "spare"])
        # Fable's own cap is a window of Fable's: its seat stays home
        home = cases["only another model's cap"][0]
        self.assertFalse(usage.failed_without_window(self.cfg, "fable", home, NOW))
        self.assertEqual(self.tries({"home": home, "spare": spare}, "fable"), ["home", "spare"])

    def test_an_unread_home_gives_way_only_to_a_login_trusted_with_room(self):
        blind, room = failed({}), {"meters": [meter(20)]}
        session, meterless = meter(30, "session", usage.SESSION_SECS, NOW + 3600), {"none": True}
        kept_none = {"meters": [], "none": True, "probe_error": "unknown: HTTP 429",
                     "stale_since": NOW - 60}
        for label, home, spare, first in (
                ("a current 5h window", blind, {"meters": [session]}, "spare"),
                ("a 5h window still trusted after a 429", blind, failed({"meters": [session]}),
                 "spare"),
                ("a week beside a warning about another cap", blind, {
                    "meters": [meter(20)], "error": "unknown: claude reported a meter without "
                                                    "a name"}, "spare"),
                ("a week, home keeping none beside a 429", kept_none, room, "spare"),
                ("a meterless answer", failed(meterless), meterless, "spare"),
                ("untouched", blind, {}, "home"),
                ("only Fable's cap", blind, {"meters": [
                    meter(20, "weekly_scoped", scope="Fable")]}, "home"),
                ("its week rolled over", blind, {"meters": [meter(20, resets=NOW - 5)]}, "home"),
                ("keeping none beside a 429", blind, kept_none, "home"),
                ("running low", blind, {"meters": [meter(98)]}, "home"),
                ("on credits", blind, {"meters": [meter(100)], "credits": 12}, "home")):
            with self.subTest(label):
                self.assertEqual(self.tries({"home": home, "spare": spare}),
                                 ["spare", "home"] if first == "spare" else ["home", "spare"])
        self.cfg["providers"]["anthropic"]["accounts"] = ["alpha", "home", "spare"]
        stale_low = failed({"meters": [meter(99)]}, at=NOW - usage.PROBE_TRUSTED_FOR - 1)
        # of logins none can read home still leads, and one last read running low comes last
        self.assertEqual(self.tries({"alpha": blind, "home": blind, "spare": room}),
                         ["spare", "home", "alpha"])
        self.assertEqual(self.tries({"alpha": stale_low, "home": room, "spare": blind}),
                         ["home", "spare", "alpha"])

if __name__ == "__main__":
    unittest.main()
