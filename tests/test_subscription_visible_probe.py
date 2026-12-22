"""Only windows and balances established by the last probe appear in display and render."""

import copy
import json
import subprocess
import time
import unittest
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe, WEEK
from agentkit import config, usage


class SubscriptionVisibleProbe(SubscriptionProbe):
    def probe_gently(self, payload, at):
        proc = subprocess.CompletedProcess(["fake.sh", "usage"], 0, json.dumps(payload), "")
        with patch.object(config, "run_adapter", return_value=proc), \
                patch.object(usage.time, "time", return_value=at):
            return usage._probe_gently(self.cfg, "acme")

    def test_refusal_logout_and_adapter_error_hide_balances(self):
        week = self.meter("weekly_all", 90)
        first = self.roundtrip(self.ask([week], NOW, credits=17, currency="USD"))
        self.assertNotIn("probed_credits", first)
        self.assertIn("Acme: $17 credits left", self.rendered(first, NOW))

        cases = (
            ("429 bare", [], "unknown: HTTP 429", {}, (True, "")),
            ("429 cached", [week], "unknown: HTTP 429", {"credits": 17, "currency": "USD"}, (True, "")),
            ("503 cached", [week], "unknown: HTTP 503", {"credits": 17, "currency": "USD"}, (True, "")),
            ("logout", [week], "unknown: HTTP 401", {"credits": 17, "currency": "USD"}, (False, "out")),
            ("diagnostic wording from adapter", [], "unknown: adapter returned no meters",
             {"credits": 17, "currency": "USD"}, (True, "")),
        )
        for label, meters, error, extra, auth_ok in cases:
            with self.subTest(label=label):
                at = NOW + 60
                failed = self.ask(meters, at, error=error, auth_ok=auth_ok, **extra)
                # Direct failed probe hides any cached balance it carried.
                self.assertNotIn("credits", usage.display_reading(failed, at))
                row = self.roundtrip(usage._kept(first, failed, at))
                snap = copy.deepcopy(row)
                view = usage.display_reading(row, at)
                self.assertEqual(row, snap)
                self.assertEqual(row["meters"], first["meters"])
                self.assertEqual((row["credits"], row["currency"]), (17.0, "USD"))
                self.assertEqual(usage.credits_left(row), 17.0)
                self.assertEqual(view["meters"], [])
                self.assertNotIn("credits", view)
                self.assertNotIn("currency", view)
                self.assertIsNone(usage._taken(view))
                self.assertEqual(usage.credits_note(view), "")
                shown = self.rendered(row, at)
                self.assertNotIn("$17", shown)
                self.assertNotIn("credits left", shown)
                if not auth_ok[0]:
                    self.assertIs(view["logged_in"], False)

    def test_balance_only_variants_and_cache_ages(self):
        week = self.meter("weekly_all", 90)
        first = self.roundtrip(self.ask([week], NOW, credits=17, currency="USD"))
        after_429 = self.roundtrip(usage._kept(
            first, self.ask([], NOW + 60, error="unknown: HTTP 429"), NOW + 60))

        # Balance-only replies (empty meters or malformed sibling) can follow a retained failure.
        for label, meters, reply, want, cur, note in (
            ("no currency", [], {"credits": 42}, 42.0, None, "42 credits left"),
            ("malformed sibling", [{"used": "bad"}], {"credits": 42}, 42.0, None, "42 credits left"),
            ("zero", [], {"credits": 0}, 0.0, None, ""),
            ("unlimited", [], {"credits": "unlimited"}, "unlimited", None, "unlimited credits"),
            ("currency change", [], {"credits": 12.5, "currency": "EUR"},
             12.5, "EUR", "€12.50 credits left"),
        ):
            with self.subTest(label=label):
                at = NOW + 120
                row = self.roundtrip(usage._kept(after_429, self.ask(meters, at, **reply), at))
                self.assertEqual((row["credits"], row["currency"]), (17.0, "USD"))
                view = usage.display_reading(row, at)
                self.assertEqual(view["meters"], [])
                self.assertEqual(view["credits"], want)
                self.assertEqual(view.get("currency"), cur)
                self.assertEqual(usage._taken(view), at)
                self.assertEqual(usage.as_of(view, at + 3600),
                                 time.strftime("as of %H:%M", time.gmtime(at)))
                self.assertEqual(usage.credits_note(view), note)
                shown = self.rendered(row, at)
                self.assertNotIn("$17", shown)
                if note:
                    self.assertIn(f"Acme: {note}", shown)
                else:
                    self.assertNotIn("credits left", shown)

        # Adapter cache age: strips_timestamp keeps its own date or stays undated.
        self.plugin.usage["strips_timestamp"] = True
        self.plugin.usage_extra = lambda out, data, state: out.__setitem__(
            "fetched_at", usage._number(data.get("measured_at")))
        for measured_at, want_at in ((NOW + 30, NOW + 30), (None, None)):
            extra = {"measured_at": measured_at} if measured_at is not None else {}
            row = self.roundtrip(usage._kept(
                after_429, self.ask([], NOW + 180, credits=42, **extra), NOW + 180))
            view = usage.display_reading(row, NOW + 180)
            self.assertEqual((view["credits"], usage._taken(view)), (42.0, want_at))

        # A fresh metered probe without credits clears any prior balance.
        self.plugin.usage["strips_timestamp"] = False
        cleared = self.roundtrip(usage._kept(
            after_429, self.ask([self.meter("weekly_all", 30)], NOW + 240), NOW + 240))
        view = usage.display_reading(cleared, NOW + 240)
        self.assertNotIn("credits", view)
        self.assertNotIn("credits left", self.rendered(cleared, NOW + 240))

    def test_turn_and_rollover_never_restore_stale_or_redate_valid_balance(self):
        week = self.meter("weekly_all", 90)
        first = self.roundtrip(self.ask([week], NOW, credits=17, currency="USD"))
        reset = NOW + SESSION

        for label, reply, want_credits, want_note in (
            ("429", {"error": "unknown: HTTP 429"}, None, ""),
            ("balance-only", {"credits": 42}, 42.0, "42 credits left"),
        ):
            with self.subTest(label=label):
                probe_at = NOW + 60
                self.roundtrip(usage._kept(first, self.ask([], probe_at, **reply), probe_at))
                # Clock step-back and forward session-only turns.
                for turn_at, used in ((NOW + 45, 25), (NOW + 120, 35)):
                    with patch.object(usage.time, "time", return_value=turn_at):
                        self.assertTrue(usage.record_turn_meters(
                            self.cfg, "acme", [self.meter("session", used, SESSION)]))
                    row = usage._cached_provider("acme")
                    view = usage.display_reading(row, turn_at)
                    self.assertEqual([m["used"] for m in view["meters"]], [used])
                    self.assertEqual(view.get("credits"), want_credits)
                    self.assertNotIn("currency", view)
                    if want_credits is not None:
                        self.assertEqual(view["credits_at"], probe_at)
                # After session rollover (and _without_past disk round trip), balance & age hold.
                rolled = self.roundtrip(usage._without_past(row, reset, "the cache"))
                for candidate in (row, rolled):
                    view = usage.display_reading(candidate, reset)
                    self.assertEqual(view["meters"], [])
                    self.assertEqual(view.get("credits"), want_credits)
                    self.assertNotIn("currency", view)
                    self.assertEqual(usage._taken(view),
                                     probe_at if want_credits is not None else None)
                    self.assertEqual(usage.credits_note(view), want_note)
                shown = self.rendered(rolled, reset)
                self.assertNotIn("$17", shown)
                if want_note:
                    self.assertIn(f"Acme: {want_note}", shown)
                else:
                    self.assertNotIn("credits left", shown)

        # A valid metered balance keeps its own measurement time through a turn and rollover.
        self.roundtrip(first)
        with patch.object(usage.time, "time", return_value=NOW + 120):
            self.assertTrue(usage.record_turn_meters(
                self.cfg, "acme", [self.meter("session", 25, SESSION)]))
        row = usage._cached_provider("acme")
        view = usage.display_reading(row, NOW + WEEK + 1)
        self.assertEqual((view["credits"], view["currency"], usage._taken(view)), (17.0, "USD", NOW))

    def test_scoped_reset_after_429_and_balance_only(self):
        self.plugin.usage["reset"] = True
        kinds = [{"kind": "Alpha", "left": 1, "usable": True}]
        initial = {
            "meters": [self.meter("weekly_all", 90), self.meter("weekly_scoped", 100, scope="Alpha")],
            "credits": 17, "currency": "USD", "resets": 1, "reset_kinds": kinds, "error": None,
        }
        probe_at = NOW + usage.PROBE_EVERY
        reset_at = probe_at + 10
        modes = (
            ("meters", {"code": "reset", "available": 0, "meters": [
                self.meter("weekly_all", 5), self.meter("weekly_scoped", 5, scope="Alpha")]}),
            ("weekly_used", {"code": "reset", "available": 0, "weekly_used": 5,
                             "resets_at": NOW + WEEK}),
        )
        replies = (
            ("429", {"meters": initial["meters"], "credits": 17, "currency": "USD",
                     "error": "unknown: HTTP 429"}, None, ""),
            ("balance-only", {"meters": [], "credits": 42, "error": None}, 42.0, "42 credits left"),
        )
        for reply_label, second, want_credits, want_note in replies:
            for mode, reset_reply in modes:
                with self.subTest(reply=reply_label, mode=mode):
                    usage._lock("acme").unlink(missing_ok=True)
                    self.probe_gently(initial, NOW)
                    self.probe_gently(second, probe_at)
                    with patch.object(usage.time, "time", return_value=reset_at), \
                            patch.object(usage, "_adapter_json", return_value=reset_reply):
                        self.assertEqual(usage.replenish(self.cfg, "acme", kind="Alpha"), (True, 0.0))
                    row = usage._cached_provider("acme")
                    self.assertEqual((row["credits"], row["currency"]), (17.0, "USD"))
                    view = usage.display_reading(row, reset_at)
                    self.assertTrue(view["meters"])
                    self.assertTrue(all(m["used"] == 5 for m in view["meters"]))
                    self.assertEqual(view.get("credits"), want_credits)
                    self.assertNotIn("currency", view)
                    shown = self.rendered(row, reset_at)
                    self.assertIn("Acme: Alpha 95% left", shown)
                    self.assertNotIn("$17", shown)
                    self.assertNotIn("$42", shown)
                    if want_note:
                        self.assertIn(f"Acme: {want_note}", shown)
                    else:
                        self.assertNotIn("credits left", shown)


if __name__ == "__main__":
    unittest.main()
