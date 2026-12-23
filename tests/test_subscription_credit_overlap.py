"""Meter-only resets and turns preserve the latest disk balance evidence across overlaps."""

import json
import os
import subprocess
import unittest
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe, WEEK
from agentkit import config, usage


class SubscriptionCreditOverlap(SubscriptionProbe):
    def setUp(self):
        super().setUp()
        self.plugin.usage["reset"] = True
        self.probes = 0

    def probe_gently(self, payload, at, account=None):
        proc = subprocess.CompletedProcess(["fake.sh", "usage"], 0, json.dumps(payload), "")

        def run(argv, **_kw):
            self.probes += 1
            return proc

        with patch.object(config, "run_adapter", side_effect=run), \
                patch.object(usage.time, "time", return_value=at):
            return usage._probe_gently(self.cfg, "acme", account)

    def test_reset_preserves_latest_disk_balance_across_concurrent_probes(self):
        week100 = [self.meter("weekly_all", 100)]
        initial = {"meters": week100, "credits": 17, "currency": "USD", "resets": 2, "error": None}
        probe_at = NOW + usage.PROBE_EVERY + 5
        cases = (
            ("429", {**initial, "error": "unknown: HTTP 429"}, None, None, "", (17.0, "USD")),
            ("balance-only 42 CAD", {"meters": [], "credits": 42, "currency": "CAD", "resets": 2,
                                     "error": None}, 42.0, "CAD", "CAD 42 credits left", (17.0, "USD")),
            ("metered 42 CAD", {"meters": week100, "credits": 42, "currency": "CAD", "resets": 2,
                                "error": None}, 42.0, "CAD", "CAD 42 credits left", None),
            ("valid no credits", {"meters": week100, "resets": 2, "error": None}, None, None, "", None),
            ("zero balance", {"meters": [], "credits": 0, "resets": 2, "error": None},
             0.0, None, "", (17.0, "USD")),
            ("missing disk row", None, None, None, "", None),
        )
        modes = (
            ("meters", {"code": "reset", "available": 1, "meters": [self.meter("weekly_all", 5)]}),
            ("weekly_used", {"code": "reset", "weekly_used": 5, "resets_at": NOW + WEEK}),
        )
        for label, overlap, want_credits, want_cur, want_note, want_raw in cases:
            for mode, reset_reply in modes:
                with self.subTest(case=label, mode=mode):
                    usage._lock("acme").unlink(missing_ok=True)
                    (config.STATE / "usage.json").unlink(missing_ok=True)
                    self.probes = 0
                    self.probe_gently(initial, NOW)
                    clock = [NOW + 10]

                    def do_reset(*_a, **_kw):
                        clock[0] = probe_at + 5
                        if overlap is None:
                            (config.STATE / "usage.json").unlink(missing_ok=True)
                        else:
                            self.probe_gently(overlap, probe_at)
                        return reset_reply

                    with patch.object(usage.time, "time", side_effect=lambda: clock[0]), \
                            patch.object(usage, "_adapter_json", side_effect=do_reset):
                        self.assertEqual(usage.replenish(self.cfg, "acme"), (True, 1.0))

                    self.assertEqual(self.probes, 1 if overlap is None else 2)
                    row = usage._cached_provider("acme")
                    self.assertEqual(row["resets"], 1.0)
                    if want_raw is not None:
                        self.assertEqual((row["credits"], row["currency"]), want_raw)
                        self.assertEqual(usage.credits_left(row), want_raw[0])
                    view = usage.display_reading(row, clock[0])
                    self.assertEqual([m["used"] for m in view["meters"]], [5])
                    self.assertEqual((view.get("credits"), view.get("currency"),
                                      usage.credits_note(view)), (want_credits, want_cur, want_note))
                    if want_credits is not None:
                        self.assertEqual(view["credits_at"], probe_at)
                        rolled = usage.display_reading(row, NOW + WEEK + 1)
                        self.assertEqual((rolled["credits"], rolled.get("currency"),
                                          usage._taken(rolled)), (want_credits, want_cur, probe_at))
                    shown = self.rendered(row, clock[0])
                    self.assertIn("95%", shown)
                    self.assertNotIn("$17", shown)
                    if want_note:
                        self.assertIn(f"Acme: {want_note}", shown)
                    else:
                        self.assertNotIn("credits left", shown)

    def test_same_account_isolation_and_legacy_failed_flags_cleared(self):
        self.cfg["providers"]["acme"]["accounts"] = ["default", "second"]
        week100 = [self.meter("weekly_all", 100)]
        self.probe_gently({"meters": week100, "credits": 17, "currency": "USD", "resets": 2,
                           "error": None}, NOW, "default")
        self.probe_gently({"meters": week100, "credits": 99, "currency": "EUR", "resets": 2,
                           "error": None}, NOW, "second")
        probe_at = NOW + usage.PROBE_EVERY + 5

        def overlap_other(*_a, **_kw):
            self.probe_gently({"meters": [], "credits": 42, "currency": "CAD", "resets": 2,
                               "error": None}, probe_at, "second")
            return {"code": "reset", "available": 1, "meters": [self.meter("weekly_all", 5)]}

        with patch.object(usage.time, "time", return_value=NOW + 10), \
                patch.object(usage, "_adapter_json", side_effect=overlap_other):
            self.assertEqual(usage.replenish(self.cfg, "acme", account="default"), (True, 1.0))

        first = usage.display_reading(usage._cached_provider("acme", "default"), NOW + 10)
        second = usage.display_reading(usage._cached_provider("acme", "second"), probe_at)
        self.assertEqual((first["credits"], first["currency"]), (17.0, "USD"))
        self.assertEqual((second["credits"], second["currency"]), (42.0, "CAD"))

        # Legacy failed row without probed_credits keeps explicit absence when flags are cleared.
        self.cfg["providers"]["acme"].pop("accounts")
        legacy = {**self.ask(week100, NOW, credits=17, currency="USD"),
                  "resets": 2.0, "probe_error": "unknown: HTTP 429", "probe_failed_at": NOW + 30}
        legacy.pop("probed_credits", None)
        self.roundtrip(legacy)
        usage._lock("acme").write_text(repr(NOW + 30))
        with patch.object(usage.time, "time", return_value=NOW + 40), \
                patch.object(usage, "_adapter_json", return_value={
                    "code": "reset", "available": 1, "meters": [self.meter("weekly_all", 5)]}):
            self.assertEqual(usage.replenish(self.cfg, "acme"), (True, 1.0))
        row = usage._cached_provider("acme")
        self.assertEqual((row["credits"], row["currency"], row["resets"]), (17.0, "USD", 1.0))
        self.assertNotIn("credits", usage.display_reading(row, NOW + 40))

    def test_meter_only_turn_preserves_latest_disk_balance_and_measurement_time(self):
        first = self.ask([self.meter("weekly_all", 90)], NOW, credits=17, currency="USD")
        probe_at, turn_at = NOW + 60, NOW + 120
        cases = (
            ("429", usage._kept(first, self.ask([], probe_at, error="unknown: HTTP 429"), probe_at),
             None, None, None),
            ("42 CAD", usage._kept(first, self.ask([], probe_at, credits=42, currency="CAD"),
                                   probe_at), 42.0, "CAD", probe_at),
            ("zero", usage._kept(first, self.ask([], probe_at, credits=0), probe_at),
             0.0, None, probe_at),
            ("no credits", self.ask([self.meter("weekly_all", 90)], probe_at), None, None, None),
            ("legacy 429", {**first, "probe_error": "unknown: HTTP 429",
                            "probe_failed_at": probe_at}, None, None, None),
        )
        real_patch = usage._patch
        for label, disk_row, want_credits, want_cur, want_at in cases:
            with self.subTest(case=label):
                self.roundtrip(first)

                def interleave(provider, prov, account=None, **kw):
                    real_patch(provider, disk_row, account)
                    return real_patch(provider, prov, account, **kw)

                with patch.object(usage, "_patch", side_effect=interleave), \
                        patch.object(usage.time, "time", return_value=turn_at):
                    self.assertTrue(usage.record_turn_meters(
                        self.cfg, "acme", [self.meter("session", 25, SESSION)]))
                row = usage._cached_provider("acme")
                self.assertEqual((row["credits"], row["currency"]), (17.0, "USD"))
                view = usage.display_reading(row, turn_at)
                self.assertEqual([m["used"] for m in view["meters"]], [90, 25])
                self.assertEqual((view.get("credits"), view.get("currency")),
                                 (want_credits, want_cur))
                rolled = usage.display_reading(row, NOW + WEEK + 1)
                self.assertEqual((rolled.get("credits"), rolled.get("currency"),
                                  usage._taken(rolled)), (want_credits, want_cur, want_at))

        # Undated strips_timestamp balance stays undated across a turn.
        self.plugin.usage["strips_timestamp"] = True
        self.plugin.usage_extra = lambda out, data, state: out.__setitem__(
            "fetched_at", usage._number(data.get("measured_at")))
        self.roundtrip(self.ask([self.meter("weekly_all", 40)], NOW, credits=42, currency="CAD"))
        with patch.object(usage.time, "time", return_value=turn_at):
            self.assertTrue(usage.record_turn_meters(
                self.cfg, "acme", [self.meter("session", 20, SESSION)]))
        rolled = usage.display_reading(usage._cached_provider("acme"), NOW + WEEK + 1)
        self.assertEqual((rolled["credits"], rolled["currency"], usage._taken(rolled)),
                         (42.0, "CAD", None))

    def test_slow_reset_keeps_pace_payg_eligibility_and_malformed_cap_diagnostic(self):
        self.plugin.usage["probe_every"] = 30
        self.cfg["providers"]["payg"] = {"mode": "payg"}
        self.cfg["models"]["gamma"] = {"harness": "fake", "model": "payg-gamma-1",
                                       "effort": "high", "provider": "payg"}
        self.cfg["defaults"] = {"workers": ["beta", "gamma"]}
        session = self.meter("session", 60.1, SESSION, resets_at=NOW + SESSION / 2)
        broken = {"name": "broken", "used": "bad"}
        replies = iter([
            {"meters": [self.meter("weekly_all", 100), session, broken],
             "credits": 17, "currency": "USD", "resets": 2, "error": None},
            {"meters": [], "credits": 42, "currency": "CAD", "resets": 2, "error": None},
        ])
        reset_reply = {"code": "reset", "available": 1,
                       "meters": [self.meter("weekly_all", 5), session, broken]}
        clock = [NOW]

        def fake_run(argv, **_kw):
            self.probes += 1
            return subprocess.CompletedProcess(
                ["fake.sh", "usage"], 0, json.dumps(next(replies)), "")

        def slow_reset(*_a, **_kw):
            clock[0] = NOW + 36
            usage._probe_gently(self.cfg, "acme")
            return reset_reply

        with patch.object(config, "run_adapter", side_effect=fake_run), \
                patch.object(usage.time, "time", side_effect=lambda: clock[0]), \
                patch.object(usage, "_adapter_json", side_effect=slow_reset):
            self.assertEqual(usage.replenish(self.cfg, "acme"), (True, 1.0))

        self.assertEqual(self.probes, 2)
        row = usage._cached_provider("acme")
        self.assertEqual(row["resets"], 1.0)
        self.assertEqual([m["name"] for m in row["meters"]], ["weekly_all", "session"])
        self.assertEqual(row["meters"][1]["pace"], 10.1)
        self.assertIn("without a name and a numeric used%", row["error"])
        self.assertNotIn("probe_error", row)
        providers = usage._gate_flags(
            {"acme": row, "payg": {"meters": [], "none": True, "error": None}}, clock[0], self.cfg)
        with patch.dict(os.environ, {"AK_PICK_DRAW": ""}), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(config, "active_session", return_value=None):
            self.assertEqual(usage.pick_order(self.cfg, providers, ["beta", "gamma"], quiet=True),
                             ["beta", "gamma"])
        view = usage.display_reading(row, clock[0])
        self.assertEqual([m["name"] for m in view["meters"]], ["weekly_all", "session"])
        self.assertEqual((view["credits"], view["currency"], view["credits_at"]),
                         (42.0, "CAD", NOW + 36))
        shown = self.rendered(row, clock[0])
        self.assertIn("Acme: CAD 42 credits left", shown)
        self.assertNotIn("$17", shown)


if __name__ == "__main__":
    unittest.main()
