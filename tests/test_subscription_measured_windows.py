"""A new subscription probe displays only the windows it actually measured; offline.

Exercises `_ask_probe`, `_kept`, `_without_past`, atomic `usage.json` round trips,
`display_reading` non-mutation, and `render`'s scoped cap notes across probe failures,
logouts, 0% and malformed siblings, `_beside` merges with adapter cache ages, session
rollovers, colliding scoped names, and later replacements.
"""

import copy
import json
import subprocess
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, terminal, usage

NOW, WEEK, SESSION = 10000, 604800, usage.SESSION_SECS


class SubscriptionProbe(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(usage.time, "localtime", side_effect=time.gmtime))
        self.cfg["providers"]["acme"] = {"mode": "subscription"}
        self.cfg["models"]["alpha"] = {"harness": "fake", "model": "acme-alpha-1",
                                       "effort": "high", "provider": "acme",
                                       "meter": "weekly_scoped"}
        self.cfg["models"]["beta"] = {"harness": "fake", "model": "acme-beta-1",
                                      "effort": "high", "provider": "acme"}
        self.plugin = SimpleNamespace(
            usage={"capture": False, "strips_timestamp": False, "reset": False, "none": False},
            usage_extra=lambda out, data, state: None,
            usage_recorded=lambda state, now: [],
            refusal_meter=lambda name, seconds, *_: (name, seconds),
            mode=lambda entry: None,
        )
        self.stack.enter_context(patch.object(usage, "harness_plugin", return_value=self.plugin))
        self.stack.enter_context(patch.object(config, "adapter", return_value=self.root / "fake.sh"))

    def meter(self, name, used, window=WEEK, resets_at=None, **extra):
        return {"name": name, "used": used, "window_secs": window,
                "resets_at": (NOW + window) if resets_at is None else resets_at, **extra}

    def ask(self, meters, now, *, error=None, auth_ok=(True, ""), **extra):
        payload = {"meters": meters, "error": error, **extra}
        proc = subprocess.CompletedProcess(["fake.sh", "usage"], 0, json.dumps(payload), "")
        with patch.object(config, "run_adapter", return_value=proc), \
                patch.object(usage.worker, "auth_ok", return_value=auth_ok) as self.auth:
            return usage._ask_probe(self.cfg, "acme", now)

    def roundtrip(self, record):
        usage._patch("acme", record)
        return usage._cached_provider("acme")

    def rendered(self, prov, now):
        flagged = usage._gate_flags({"acme": copy.deepcopy(prov)}, now, self.cfg)
        with patch.object(usage, "_now", return_value=now), \
                patch.object(terminal, "width", return_value=170), \
                patch.object(usage, "review_pair", return_value=None):
            return usage.render(self.cfg, flagged, [])


class SubscriptionMeasuredWindows(SubscriptionProbe):
    def test_probe_failure_and_logout_hide_retained_windows_until_refresh(self):
        first = self.roundtrip(self.ask(
            [self.meter("weekly_all", 96), self.meter("weekly_scoped", 30, scope="Alpha")], NOW))
        self.assertEqual([m["used"] for m in usage.display_reading(first, NOW)["meters"]], [96, 30])
        shown = self.rendered(first, NOW)
        self.assertIn("Acme: Alpha 70% left", shown)
        self.assertIn("weekly_scoped 70% left", shown)

        # 429 keeps the old 4%-left week for scheduling, but hides all display windows.
        failed = self.roundtrip(usage._kept(
            first, self.ask([], NOW + 60, error="unknown: HTTP 429 from api.acme.test"), NOW + 60))
        snap = copy.deepcopy(failed)
        view = usage.display_reading(failed, NOW + 60)
        self.assertEqual(failed, snap)
        self.assertEqual([m["used"] for m in failed["meters"]], [96, 30])
        self.assertIsNone(usage.provider_budget(failed, NOW + 60)[1])
        self.assertEqual((view["meters"], usage.as_of(view, NOW + 3600)), ([], ""))
        failed_shown = self.rendered(failed, NOW + 60)
        self.assertNotIn("Acme: Alpha", failed_shown)
        self.assertNotIn("weekly_scoped 70% left", failed_shown)

        # Confirmed logout keeps scheduler meters and yields no display windows.
        logged_out = self.roundtrip(usage._kept(
            failed,
            self.ask([], NOW + 120, error="unknown: HTTP 401 expired", auth_ok=(False, "logged out")),
            NOW + 120))
        self.assertIs(logged_out["logged_in"], False)
        self.assertEqual([m["used"] for m in logged_out["meters"]], [96, 30])
        out_view = usage.display_reading(logged_out, NOW + 120)
        self.assertEqual(out_view["meters"], [])
        self.assertIs(out_view["logged_in"], False)
        out_shown = self.rendered(logged_out, NOW + 120)
        self.assertNotIn("Acme: Alpha", out_shown)
        self.assertNotIn("weekly_scoped 70% left", out_shown)

        # A successful refresh directly over the failed disk record returns new meters at once.
        refreshed = self.roundtrip(usage._kept(
            logged_out, self.ask([
                self.meter("weekly_all", 12), self.meter("weekly_scoped", 15, scope="Alpha"),
            ], NOW + 180), NOW + 180))
        self.assertEqual([m["used"] for m in usage.display_reading(refreshed, NOW + 180)["meters"]],
                         [12, 15])
        self.assertIn("Acme: Alpha 85% left", self.rendered(refreshed, NOW + 180))
        # Per-model budget diagnostics remain visible when models' scheduler budgets differ.
        split = self.roundtrip(self.ask([
            self.meter("weekly_all", 20, WEEK, resets_at=NOW + WEEK / 2),
            self.meter("weekly_scoped", 80, WEEK, resets_at=NOW + WEEK / 2, scope="Alpha"),
        ], NOW))
        split_429 = usage._kept(split, self.ask([], NOW + 60, error="unknown: HTTP 429"), NOW + 60)
        self.assertIn("budget: alpha 0.4 ahead; beta 1.6 slack", self.rendered(split_429, NOW + 60))

        # A rate-limited or unavailable reply repeating cached meters is still a failed probe.
        week = self.meter("weekly_all", 90)
        first = self.ask([week], NOW)
        at = NOW + 60
        for error in ("unknown: HTTP 429", "unknown: HTTP 503 from api.acme.test",
                      "unknown: fake.sh usage timed out after 30s"):
            with self.subTest(error=error):
                failed = self.ask([week], at, error=error)
                self.auth.assert_not_called()
                self.assertEqual(failed["meters"], [])
                with patch.object(usage.history, "keep_readings") as kept_readings:
                    usage._keep_probed("acme", None, first, failed)
                    kept_readings.assert_not_called()
                row = self.roundtrip(usage._kept(first, failed, at))
                self.assertEqual(usage.display_reading(row, at)["meters"], [])
                self.assertEqual(row["fetched_at"], NOW)
                self.assertEqual(row.get("probed_meters"), first["probed_meters"])
                self.assertEqual(row["probe_error"], error)
                self.assertEqual(row["probe_failed_at"], at)
                self.assertEqual(row["stale_since"], at)
                self.assertEqual([m["used"] for m in row["meters"]], [90])
                self.assertIsNone(usage.provider_budget(row, at)[1])
                cold = self.roundtrip(usage._kept({}, failed, at))
                self.assertEqual((cold["meters"], cold["fetched_at"]), ([], None))
                self.assertNotIn("probed_meters", cold)
                self.assertEqual(usage.display_reading(cold, at)["meters"], [])

    def test_zero_percent_and_valid_meter_beside_malformed_sibling(self):
        rec = self.roundtrip(usage._kept({}, self.ask(
            [self.meter("weekly_all", 0), {"name": "broken", "used": "not-a-number"}], NOW), NOW))
        snap = copy.deepcopy(rec)
        view = usage.display_reading(rec, NOW)
        self.assertEqual(rec, snap)
        self.assertEqual([(m["name"], m["used"]) for m in view["meters"]], [("weekly_all", 0)])
        self.assertIn("without a name and a numeric used%", view["error"])
        self.assertEqual(usage._taken(view), NOW)
        # An adapter name containing refusal words still keeps valid meters beside a malformed sibling.
        at = NOW + 60
        reply = {"error": None, "meters": [
            self.meter("weekly_all", 35), {"name": "session", "used": "unavailable"}]}
        proc = subprocess.CompletedProcess(["rate-limit-proxy.sh", "usage"], 0, json.dumps(reply), "")
        with patch.object(config, "adapter", return_value=self.root / "rate-limit-proxy.sh"), \
                patch.object(config, "run_adapter", return_value=proc), \
                patch.object(usage.time, "time", return_value=at), \
                patch.object(usage.history, "keep_readings") as kept_readings:
            row = usage._probe_gently(self.cfg, "acme")
        self.assertEqual([(m["name"], m["used"]) for m in usage.display_reading(row, at)["meters"]],
                         [("weekly_all", 35)])
        self.assertEqual(row.get("probed_meters"), {"weekly_all": at})
        self.assertEqual(kept_readings.call_count, 1)
        self.assertIn("rate-limit-proxy.sh reported a meter without a name and a numeric used%",
                      row["error"])

    def test_malformed_window_length_leaves_spent_session_available(self):
        session = self.meter("session", 100, SESSION, resets_at=NOW + 600)
        valid_week = self.meter("weekly_all", 40, WEEK, resets_at=NOW + WEEK)
        for bad_window in ([], {"secs": WEEK}):
            bad = self.meter("weekly_bad", 100, bad_window, resets_at=NOW + 60000)
            # Malformed sibling in the spent probe leaves the spent session and valid cached week.
            cached_week = self.roundtrip(self.ask([valid_week], NOW))
            with_sibling = self.roundtrip(usage._kept(
                cached_week, self.ask([session, bad], NOW + 60), NOW + 60))
            self.assertEqual([(m["name"], m["used"]) for m in with_sibling["meters"]],
                             [("session", 100), ("weekly_bad", 100), ("weekly_all", 40)])
            self.assertEqual([(m["name"], m["used"])
                              for m in usage.display_reading(with_sibling, NOW + 60)["meters"]],
                             [("session", 100), ("weekly_bad", 100)])
            # Malformed duration in the carried reading leaves a fresh spent session available.
            carried = self.roundtrip(self.ask([{**bad, "used": 50}], NOW))
            merged = self.roundtrip(usage._kept(carried, self.ask([session], NOW + 60), NOW + 60))
            self.assertTrue(any(m["name"] == "session" and m["used"] == 100
                                for m in merged["meters"]))
            self.assertEqual([(m["name"], m["used"])
                              for m in usage.display_reading(merged, NOW + 60)["meters"]],
                             [("session", 100)])
        # A malformed duration on one cap does not collide with another model's None duration.
        self.cfg["models"]["beta"]["meter"] = "beta_cap"
        alpha_reset = NOW + 86400
        cached_alpha = self.roundtrip(self.ask([
            self.meter("weekly_scoped", 100, None, resets_at=alpha_reset),
        ], NOW))
        for bad_window in (str(WEEK), []):
            merged = self.roundtrip(usage._kept(cached_alpha, self.ask([
                session,
                self.meter("beta_cap", 100, bad_window, resets_at=NOW + 7200),
            ], NOW + 60), NOW + 60))
            after = NOW + 601
            with patch.object(usage.time, "time", return_value=after):
                current = usage._without_past(merged, after, "the cache")
                self.assertEqual(usage.back_at(self.cfg, "alpha", current, after), alpha_reset)
                self.assertTrue(usage.model_exhausted(self.cfg, "alpha", {"acme": current})[0])

    def test_beside_session_age_cache_age_rollover_and_replacement(self):
        cached = self.roundtrip(self.ask([
            self.meter("weekly_all", 40, WEEK, resets_at=NOW + WEEK),
            self.meter("session", 20, SESSION, resets_at=NOW + 3600),
        ], NOW))
        spent_session = [self.meter("session", 100, SESSION, resets_at=NOW + 3600)]

        # Normal adapter: spent session measured 40m later shows its own time, not the old week's.
        at = NOW + 2400
        merged = self.roundtrip(usage._kept(cached, self.ask(spent_session, at), at))
        snap = copy.deepcopy(merged)
        view = usage.display_reading(merged, at)
        view["meters"][0]["used"], view["fetched_at"] = 0, 0
        self.assertEqual(merged, snap)
        view = usage.display_reading(merged, at)
        self.assertEqual([m["name"] for m in merged["meters"]], ["session", "weekly_all"])
        self.assertIsNone(usage.provider_budget(merged, at)[1])
        self.assertEqual([(m["name"], m["used"]) for m in view["meters"]], [("session", 100)])
        self.assertEqual((usage._taken(view), usage.as_of(view, at)), (at, ""))

        # Adapter cache age: strips_timestamp plugin stamps fetched_at with earlier cache time.
        self.plugin.usage["strips_timestamp"] = True
        self.plugin.usage_extra = lambda out, data, state: out.__setitem__(
            "fetched_at", usage._number(data.get("measured_at")))
        cached_at = NOW + 500
        aged = self.roundtrip(usage._kept(cached, self.ask(spent_session, at, measured_at=cached_at), at))
        aged_view = usage.display_reading(aged, at)
        self.assertEqual([m["name"] for m in aged_view["meters"]], ["session"])
        expected_as_of = time.strftime("as of %H:%M", time.gmtime(cached_at))
        self.assertEqual((usage._taken(aged_view), usage.as_of(aged_view, at)),
                         (cached_at, expected_as_of))
        aged_shown = terminal.plain(self.rendered(aged, at))
        self.assertIn(f"note: Acme {expected_as_of}", aged_shown)
        self.assertNotIn("weekly_scoped", aged_shown)

        # Undated adapter cache stays undated instead of inheriting the retained week's age.
        undated = self.roundtrip(usage._kept(cached, self.ask(spent_session, at), at))
        undated_view = usage.display_reading(undated, at)
        self.assertEqual([m["name"] for m in undated_view["meters"]], ["session"])
        self.assertEqual((usage._taken(undated_view), usage.as_of(undated_view, at)), (None, ""))

        # Once the spent session rolls over, _without_past keeps the week for scheduling,
        # while display_reading still hides it across a disk round trip.
        after_reset = NOW + 3601
        self.assertEqual(usage.display_reading(merged, after_reset)["meters"], [])
        rolled = self.roundtrip(usage._without_past(merged, after_reset, "the cache"))
        self.assertEqual([m["name"] for m in rolled["meters"]], ["weekly_all"])
        self.assertEqual(usage.display_reading(rolled, after_reset)["meters"], [])
        rolled_shown = terminal.plain(self.rendered(rolled, after_reset))
        self.assertNotIn("60%", rolled_shown)
        self.assertNotIn("as of", rolled_shown)

        # A later real measurement replaces a retained week, both beside a live session and after.
        self.plugin.usage["strips_timestamp"] = False
        swap = self.roundtrip(usage._kept(
            merged, self.ask([self.meter("weekly_all", 100, WEEK, resets_at=NOW + WEEK)], at + 60),
            at + 60))
        swap_view = usage.display_reading(swap, at + 60)
        self.assertEqual([(m["name"], m["used"]) for m in swap_view["meters"]], [("weekly_all", 100)])
        self.assertEqual(usage._taken(swap_view), at + 60)
        for used, probe_at in ((100, after_reset + 60), (55, after_reset + 120)):
            replaced = self.roundtrip(usage._kept(
                rolled, self.ask([self.meter("weekly_all", used, WEEK, resets_at=NOW + WEEK)], probe_at),
                probe_at))
            rep_view = usage.display_reading(replaced, probe_at)
            self.assertEqual([(m["name"], m["used"]) for m in rep_view["meters"]],
                             [("weekly_all", used)])
            self.assertEqual(usage._taken(rep_view), probe_at)

    def test_colliding_names_across_scopes_and_render_scoped_notes(self):
        cached = self.roundtrip(self.ask([
            self.meter("weekly_all", 30, WEEK, resets_at=NOW + WEEK),
            self.meter("cap", 20, WEEK, resets_at=NOW + WEEK, scope="Alpha"),
            self.meter("cap", 25, WEEK, resets_at=NOW + WEEK, scope="Gamma"),
        ], NOW))
        at = NOW + 120
        merged = self.roundtrip(usage._kept(cached, self.ask([
            self.meter("cap", 100, SESSION, resets_at=NOW + 3600, scope="Alpha"),
            self.meter("cap", 100, SESSION, resets_at=NOW + 3600, scope="Beta"),
        ], at), at))
        view = usage.display_reading(merged, at)
        self.assertEqual([(m["name"], m["scope"], m["used"]) for m in view["meters"]],
                         [("cap", "Alpha", 100), ("cap", "Beta", 100)])
        shown = self.rendered(merged, at)
        self.assertIn("Acme: Alpha 0% left", shown)
        self.assertIn("Acme: Beta 0% left", shown)
        self.assertNotIn("Acme: Alpha 80% left", shown)
        self.assertNotIn("Acme: Gamma", shown)

        # After those session caps roll over, none of the retained weekly caps leak into render.
        rolled = self.roundtrip(usage._without_past(merged, NOW + 3601, "the cache"))
        after_shown = self.rendered(rolled, NOW + 3601)
        for scope in ("Alpha", "Beta", "Gamma"):
            self.assertNotIn(f"Acme: {scope}", after_shown)

    def test_recorded_turn_refusal_leaves_probe_week_unretained(self):
        probed = self.roundtrip(self.ask(
            [self.meter("weekly_all", 64, WEEK, resets_at=NOW + WEEK)], NOW))
        self.plugin.usage_recorded = lambda state, at: [
            self.meter("quota", 100, SESSION, resets_at=NOW + 120)]
        usage._store(self.cfg, {"acme": probed}, NOW + 60)
        stored = usage._cached_provider("acme")
        self.assertEqual([m["name"] for m in stored["meters"]], ["quota", "weekly_all"])
        self.assertFalse(stored["meters"][1].get("retained"))
        self.assertEqual([m["name"] for m in usage.display_reading(stored, NOW + 121)["meters"]],
                         ["weekly_all"])


if __name__ == "__main__":
    unittest.main()
