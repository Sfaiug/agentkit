"""A delayed seat or automatic turn reading cannot reverse a confirmed logout."""

import json
import subprocess
import unittest
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe
from agentkit import config, usage


class SubscriptionLogoutRender(SubscriptionProbe):
    def shown(self, now, account=None):
        row = usage._cached_provider("acme", account)
        return [m["used"] for m in usage.display_reading(row, now)["meters"]]

    def turn(self, meter, at, *, account=None, asked=False):
        return usage.record_turn_meters(self.cfg, "acme", [meter], account=account,
                                        now=at, asked=asked)

    def probe_reply(self, meters, error=None):
        payload = {"meters": meters, "error": error}
        return subprocess.CompletedProcess(["fake.sh", "usage"], 0, json.dumps(payload), "")

    def probe_ok(self, meters, at):
        with patch.object(config, "run_adapter", return_value=self.probe_reply(meters)), \
                patch.object(usage.time, "time", return_value=at):
            return usage._probe_gently(self.cfg, "acme")

    def run_logout_probe(self, started, confirmed, *, account=None, can_lock=True):
        clock = [started]

        def expired(*_a, **_kw):
            clock[0] = confirmed
            return False, "expired"

        lock = usage._lock("acme", account)
        if not can_lock:
            lock.unlink(missing_ok=True)
            lock.mkdir()
        try:
            with patch.object(config, "run_adapter", return_value=self.probe_reply([], "HTTP 403")), \
                    patch.object(usage.worker, "auth_ok", side_effect=expired), \
                    patch.object(usage.time, "time", side_effect=lambda: clock[0]):
                return usage._probe_gently(self.cfg, "acme", account)
        finally:
            if not can_lock:
                lock.rmdir()

    def test_logout_probe_disk_record_and_delayed_turn_ordering(self):
        week = self.meter("weekly_all", 90)
        started, confirmed = NOW + 60, NOW + 72

        # Unlocked fallback and backward clock step during probe both take max(start, done).
        for can_lock, done, want_at in (
            (False, confirmed, confirmed),
            (True, started - 10, started),
            (True, confirmed, confirmed),
        ):
            with self.subTest(can_lock=can_lock, done=done):
                usage._lock("acme").unlink(missing_ok=True)
                self.roundtrip(self.ask([week], NOW))
                row = self.run_logout_probe(started, done, can_lock=can_lock)
                checked = usage._cached_provider("acme") if can_lock else row
                self.assertIs(checked["logged_in"], False)
                self.assertEqual(checked["probe_failed_at"], started)
                self.assertEqual(checked["stale_since"], started)
                self.assertEqual(checked["logged_out_at"], want_at)
                self.assertEqual(checked["fetched_at"], NOW)
                self.assertIsNone(usage.provider_budget(checked, started + usage.PROBE_TRUSTED_FOR)[1])
                self.assertEqual(
                    usage.provider_budget(checked, started + usage.PROBE_TRUSTED_FOR + 1)[1],
                    "HTTP 403")
                self.assertEqual(usage.display_reading(checked, want_at)["meters"], [])

        # Probe cadence still runs from probe start, not auth completion.
        with patch.object(usage.time, "time", return_value=started + usage.PROBE_EVERY - 1):
            self.assertTrue(usage._cooling("acme"))
        with patch.object(usage.time, "time", return_value=started + usage.PROBE_EVERY):
            self.assertFalse(usage._cooling("acme"))

        # Test directly against the locked _probe_gently disk record before any other write.
        for measured, meter, asked in (
            (started - 1, self.meter("session", 20, SESSION), True),
            (started + 2, self.meter("weekly_all", 70), False),
            (confirmed, self.meter("weekly_scoped", 30, scope="Alpha"), True),
        ):
            self.assertFalse(self.turn(meter, measured, asked=asked))
            still = usage._cached_provider("acme")
            self.assertIs(still["logged_in"], False)
            self.assertEqual(still["probe_error"], "HTTP 403")
            self.assertEqual(still["probe_failed_at"], started)
            self.assertEqual(still["fetched_at"], NOW)
            self.assertEqual(self.shown(confirmed + 1), [])

        # A later failure that asks no auth brings nothing from before the logout back.
        at = started + usage.PROBE_EVERY
        later = usage._kept(still, self.ask([], at, error="unknown: HTTP 429"), at)
        self.assertEqual(usage.display_reading(later, at)["meters"], [])

        # Fresh session at 10073 recovers [25] and clears no-login while keeping cutoff and week age.
        self.assertTrue(self.turn(self.meter("session", 25, SESSION), confirmed + 1))
        recovered = usage._cached_provider("acme")
        self.assertNotIn("logged_in", recovered)
        self.assertEqual(recovered["logged_out_at"], confirmed)
        self.assertEqual(self.shown(confirmed + 1), [25])
        held_week, = [m for m in recovered["meters"] if m["name"] == "weekly_all"]
        self.assertEqual((held_week["used"], held_week["measured_at"], held_week.get("retained")),
                         (90, NOW, True))

        # Delayed week (10062) and absent-window capture (10072) stay rejected; view stays [25].
        self.assertFalse(self.turn(self.meter("weekly_all", 70), started + 2))
        self.assertFalse(self.turn(self.meter("weekly_scoped", 40, scope="Alpha"), confirmed))
        self.assertEqual(self.shown(confirmed + 2), [25])

        # Distinct windows after logout may arrive out of order and keep their own ages.
        self.assertTrue(self.turn(self.meter("session", 30, SESSION), confirmed + 8))
        self.assertTrue(self.turn(self.meter("weekly_all", 50), confirmed + 2))
        self.assertEqual(self.shown(confirmed + 9), [50, 30])
        by_name = {m["name"]: m["measured_at"] for m in usage._cached_provider("acme")["meters"]}
        self.assertEqual(by_name, {"weekly_all": confirmed + 2, "session": confirmed + 8})
        self.assertFalse(self.turn(self.meter("session", 10, SESSION), confirmed + 7))

    def test_session_probe_keeps_cutoff_forward_and_drops_on_clock_step_back(self):
        started, confirmed = NOW + 60, NOW + 72
        for session_used in (25, 100):
            with self.subTest(session_used=session_used):
                usage._lock("acme").unlink(missing_ok=True)
                self.roundtrip(self.ask([self.meter("weekly_all", 90)], NOW))
                self.run_logout_probe(started, confirmed)
                probe_at = started + usage.PROBE_EVERY
                probed = self.probe_ok([self.meter("session", session_used, SESSION)], probe_at)
                self.assertNotIn("logged_in", probed)
                self.assertEqual(probed["logged_out_at"], confirmed)
                self.assertEqual(self.shown(probe_at), [session_used])
                if session_used == 100:
                    self.assertEqual(probed["fetched_at"], NOW)
                # Delayed week (10062) and pre-probe session cannot sneak in beside the probe.
                self.assertFalse(self.turn(self.meter("weekly_all", 70), started + 2))
                self.assertFalse(self.turn(self.meter("session", 15, SESSION), probe_at - 1))
                self.assertEqual(self.shown(probe_at + 1), [session_used])
                # A real post-logout weekly measurement restores it, even out of order before probe_at.
                self.assertTrue(self.turn(self.meter("weekly_all", 50), confirmed + 2))
                self.assertEqual(self.shown(probe_at + 2), [session_used, 50])

        # Backward clock step + fresh probe (25% or spent 100%) allows corrected-time turns.
        self.plugin.turn_windows = ["session"]
        for session_used, prior_turn, stepped, auto in (
            (25, False, NOW + 30, False),
            (100, True, NOW + 30, True),
            (100, False, NOW - 500, False),
        ):
            with self.subTest(step_back=(session_used, prior_turn, stepped)):
                usage._lock("acme").unlink(missing_ok=True)
                usage._lock("acme", kind="turn").unlink(missing_ok=True)
                self.roundtrip(self.ask([self.meter("weekly_all", 90)], NOW))
                self.run_logout_probe(started, confirmed)
                if prior_turn:
                    self.assertTrue(self.turn(self.meter("session", 25, SESSION), confirmed + 1))
                recovered = self.probe_ok([self.meter("session", session_used, SESSION)], stepped)
                self.assertNotIn("logged_out_at", recovered)
                self.assertNotIn("logged_in", recovered)
                self.assertFalse(self.turn(self.meter("session", 10, SESSION), stepped - 1))
                if auto:
                    with patch.object(usage.time, "time", return_value=stepped + 10), \
                            patch.object(usage.usage_turn, "meters",
                                         return_value=[self.meter("session", 40, SESSION)]):
                        row = usage._probe_gently(self.cfg, "acme", turn=True)
                    self.assertEqual([m["used"] for m in usage.display_reading(row, stepped + 11)["meters"]],
                                     [40])
                else:
                    self.assertTrue(self.turn(self.meter("session", 40, SESSION), stepped + 10))
                    self.assertEqual(self.shown(stepped + 11), [40])
                self.assertTrue(self.turn(self.meter("weekly_all", 50), stepped + 20))
                self.assertEqual(self.shown(stepped + 21), [40, 50])

    def test_legacy_logout_fallback_and_per_login_isolation(self):
        started, confirmed = NOW + 60, NOW + 72
        self.roundtrip(self.ask([self.meter("weekly_all", 90)], NOW))
        logged_out = self.run_logout_probe(started, confirmed)
        for drop in (("logged_out_at",), ("logged_out_at", "probe_failed_at")):
            with self.subTest(drop=drop):
                legacy = {k: v for k, v in logged_out.items() if k not in drop}
                self.roundtrip(legacy)
                for at in (started - 1, started):
                    self.assertFalse(self.turn(self.meter("session", 25, SESSION), at))
                self.assertTrue(self.turn(self.meter("session", 35, SESSION), started + 1))
                self.assertEqual(usage._cached_provider("acme")["logged_out_at"], started)
                self.assertFalse(self.turn(self.meter("weekly_scoped", 80, scope="Alpha"),
                                           started - 1))
                self.assertEqual(self.shown(started + 2), [35])

        # Logout cutoff is per-login: logging out default does not block second.
        self.cfg["providers"]["acme"]["accounts"] = ["default", "second"]
        for acct in ("default", "second"):
            usage._patch("acme", self.ask([self.meter("weekly_all", 90)], NOW), acct)
        self.run_logout_probe(started, confirmed, account="default")
        self.assertFalse(self.turn(self.meter("weekly_all", 70), started + 2, account="default"))
        self.assertTrue(self.turn(self.meter("weekly_all", 70), started + 2, account="second"))
        self.assertEqual(self.shown(confirmed + 1, "default"), [])
        self.assertEqual(self.shown(confirmed + 1, "second"), [70])

    def test_delayed_automatic_turn_losing_to_logout_returns_current_record(self):
        self.plugin.turn_windows = ["session"]
        started, confirmed = NOW + 60, NOW + 72
        for returned in ([self.meter("session", 25, SESSION)], []):
            with self.subTest(returned=bool(returned)):
                usage._lock("acme").unlink(missing_ok=True)
                usage._lock("acme", kind="turn").unlink(missing_ok=True)
                first = self.roundtrip(self.ask([self.meter("session", 100, SESSION)], NOW))

                def finish(harness, account):
                    self.run_logout_probe(started, confirmed)
                    return returned

                with patch.object(usage.time, "time", return_value=started - 1), \
                        patch.object(usage.usage_turn, "meters", side_effect=finish):
                    row = usage._read_by_turn(self.cfg, "acme", None, first)
                self.assertIs(row.get("logged_in"), False)
                self.assertEqual(row.get("logged_out_at"), confirmed)
                self.assertEqual(usage.display_reading(row, confirmed + 1)["meters"], [])
                self.assertIs(usage._cached_provider("acme").get("logged_in"), False)

        # An asked turn measured after logout succeeds and stamps asked_at.
        self.assertTrue(self.turn(self.meter("session", 25, SESSION), confirmed + 1, asked=True))
        row = usage._cached_provider("acme")
        self.assertNotIn("logged_in", row)
        self.assertEqual(row["meters"][0]["asked_at"], confirmed + 1)


if __name__ == "__main__":
    unittest.main()
