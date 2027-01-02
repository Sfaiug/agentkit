"""Menu weekly bars, scoped notes, session limits, and ages come only from visible windows; offline."""

import copy
import json
import subprocess
import time
import unittest
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, WEEK, SubscriptionProbe
from fixtures.subscriptions import number
from agentkit import config, menu, terminal, usage


class SubscriptionMenuWindows(SubscriptionProbe):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(menu.time, "localtime", side_effect=time.gmtime))
        self.stack.enter_context(patch.object(usage, "collect", side_effect=AssertionError("probe")))

    def view(self, now, label="Acme"):
        """(cell text, grid text, plain detail) for `label` at `now`."""
        with patch.object(menu.time, "time", return_value=now):
            cells = menu.usage_cells(self.cfg, now=now)
            idx = number(self.cfg, label)
            grid = terminal.plain("\n".join(menu.usage_lines(self.cfg, 100)))
            detail = terminal.plain(menu.usage_detail(self.cfg, idx, now=now))
        return cells[idx - 1][3], grid, detail

    def test_429_and_session_turn_never_draw_retained_week_until_measured(self):
        first = self.roundtrip(self.ask([
            self.meter("weekly_all", 90),
            self.meter("weekly_scoped", 30, scope="Alpha"),
        ], NOW))
        cell, grid, detail = self.view(NOW)
        self.assertEqual((cell, "10% left" in grid, "Alpha 70% left" in detail),
                         ("10% left", True, True))

        # HTTP 429 keeps scheduling data on disk but soon hides weekly bars and scoped notes.
        failed = self.roundtrip(usage._kept(
            first, self.ask([], NOW + 60, error="unknown: HTTP 429 from api.acme.test"), NOW + 60))
        self.assertEqual([m["used"] for m in failed["meters"]], [90, 30])
        self.assertIsNone(usage.provider_budget(failed, NOW + 60)[1])
        cell, grid, detail = self.view(NOW + 1900)
        self.assertEqual((cell, "10% left" in grid, detail),
                         ("—  no reading yet", False, "Acme no reading yet"))

        # A fresh session turn (75% left) never revives the retained 10% week or scoped cap.
        session = self.meter("session", 25, SESSION, resets_at=NOW + SESSION)
        self.assertTrue(usage.record_turn_meters(self.cfg, "acme", [session], now=NOW + 120))
        stored = usage._cached_provider("acme")
        self.assertEqual([m["used"] for m in stored["meters"]], [90, 30, 25])
        cell, grid, detail = self.view(NOW + 120)
        self.assertEqual((cell, "10% left" in grid, detail),
                         ("—  no weekly meter", False, "Acme no weekly meter · 5h 75% left"))

        # Session rollover (before and after cache cleanup) still never draws the retained week.
        after = NOW + SESSION + 1
        for row, why in ((stored, "no weekly meter"),
                         (usage._without_past(stored, after, "the cache"), "no reading yet")):
            self.roundtrip(row)
            self.assertEqual([m["name"] for m in row["meters"] if m["name"] != "session"],
                             ["weekly_all", "weekly_scoped"])
            cell, grid, detail = self.view(after)
            self.assertEqual((cell, "10% left" in grid, detail),
                             (f"—  {why}", False, f"Acme {why}"))

        # A new measured week restores the bar without leaking the still-retained scoped cap.
        self.assertTrue(usage.record_turn_meters(
            self.cfg, "acme", [self.meter("weekly_all", 40, resets_at=after + WEEK)], now=after + 10))
        cell, grid, detail = self.view(after + 10)
        self.assertEqual((cell, "60% left" in grid, "resets " in detail, "Alpha" in detail),
                         ("60% left", True, True, False))

    def test_spent_session_probe_retains_week_off_screen_and_uses_display_age(self):
        cached = self.roundtrip(self.ask([
            self.meter("weekly_all", 90, WEEK, resets_at=NOW + WEEK),
            self.meter("session", 20, SESSION, resets_at=NOW + 3600),
        ], NOW))
        at = NOW + 2400
        merged = self.roundtrip(usage._kept(
            cached, self.ask([self.meter("session", 100, SESSION, resets_at=NOW + 3600)], at), at))
        self.assertEqual([m["name"] for m in merged["meters"]], ["session", "weekly_all"])
        cell, grid, detail = self.view(at)
        self.assertEqual((cell, "10% left" in grid, "5h spent until" in detail, "as of" in detail),
                         ("—  no weekly meter", False, True, False))

        # Rolling over the spent session still hides the retained week after cleanup.
        after = NOW + 3601
        for row, why in ((merged, "no weekly meter"),
                         (usage._without_past(merged, after, "the cache"), "no reading yet")):
            self.roundtrip(row)
            cell, grid, detail = self.view(after)
            self.assertEqual((cell, "10% left" in grid, detail),
                             (f"—  {why}", False, f"Acme {why}"))

        # A spent week merged beside a retained older session hides the session and uses the week's age.
        spent_week = self.roundtrip(usage._kept(
            cached, self.ask([self.meter("weekly_all", 100, WEEK, resets_at=NOW + WEEK)], at), at))
        self.assertEqual(spent_week["fetched_at"], NOW)
        cell, _, detail = self.view(at)
        self.assertTrue(cell.startswith("empty until "), cell)
        self.assertNotIn("as of", detail)
        self.assertNotIn("5h ", detail)

        # A new measured week restores the bar.
        self.roundtrip(usage._kept(
            spent_week, self.ask([self.meter("weekly_all", 35, WEEK, resets_at=NOW + WEEK)],
                                 after + 60), after + 60))
        cell, grid, _ = self.view(after + 60)
        self.assertEqual((cell, "65% left" in grid), ("65% left", True))

    def test_logout_trusts_writer_ordering_and_recovered_week_rollover(self):
        self.roundtrip(self.ask([self.meter("weekly_all", 90)], NOW))
        logout_reply = subprocess.CompletedProcess(
            ["fake.sh", "usage"], 0, json.dumps({"meters": [], "error": "HTTP 403"}), "")
        with patch.object(config, "run_adapter", return_value=logout_reply), \
                patch.object(usage.worker, "auth_ok", return_value=(False, "expired")), \
                patch.object(usage.time, "time", return_value=10060):
            usage._probe_gently(self.cfg, "acme")
        cell, grid, detail = self.view(10060)
        self.assertEqual((cell, "10% left" in grid, detail),
                         ("—  no login", False, "Acme no login"))

        # A late pre-logout render dated 10030 is rejected and keeps `no login`.
        self.assertFalse(usage.record_turn_meters(
            self.cfg, "acme", [self.meter("weekly_all", 20)], now=10030))
        self.assertEqual((self.view(10065)[0], self.view(10065)[2]),
                         ("—  no login", "Acme no login"))

        # An automatic turn at 10090 showing 60% weekly left restores that bar.
        self.assertTrue(usage.record_turn_meters(
            self.cfg, "acme", [self.meter("weekly_all", 40, resets_at=10500)],
            now=10090, asked=True))
        cell, grid, detail = self.view(10090)
        self.assertEqual((cell, "60% left" in grid, "resets " in detail), ("60% left", True, True))

        # A recovered week rolling over stays `window reset` after cache cleanup.
        recovered = usage._cached_provider("acme")
        self.assertEqual(self.view(10501)[0], "—  window reset")
        self.roundtrip(usage._without_past(recovered, 10501, "the cache"))
        self.assertEqual((self.view(10501)[0], self.view(10501)[2]),
                         ("—  window reset", "Acme window reset"))

        # A session measured at 10180 arriving before a week measured at 10120 leaves both visible.
        self.roundtrip(recovered)
        self.assertTrue(usage.record_turn_meters(
            self.cfg, "acme", [self.meter("session", 25, SESSION, resets_at=NOW + SESSION)],
            now=10180))
        self.assertTrue(usage.record_turn_meters(
            self.cfg, "acme", [self.meter("weekly_all", 30, resets_at=10500)], now=10120))
        cell, grid, detail = self.view(10190)
        self.assertEqual((cell, "70% left" in grid, "5h 75% left" in detail),
                         ("70% left", True, True))

    def test_zero_independent_accounts_diagnostics_and_malformed_siblings(self):
        # Real zero used (100% left) and zero left (empty).
        self.roundtrip(self.ask([self.meter("weekly_all", 0)], NOW))
        self.assertEqual(self.view(NOW)[0], "100% left")
        self.roundtrip(self.ask([self.meter("weekly_all", 100)], NOW))
        self.assertTrue(self.view(NOW)[0].startswith("empty until "))

        # Existing diagnostics for absent, reset, malformed, and scoped-only windows.
        refused_reset = usage._kept(
            self.ask([self.meter("weekly_all", 40, resets_at=NOW - 1)], NOW - 60),
            self.ask([], NOW - 10, error="HTTP 429"), NOW - 10)
        for prov, why in (({}, "no reading yet"),
                          ({"meters": [self.meter("weekly_all", 40, resets_at=NOW - 1)]}, "window reset"),
                          (refused_reset, "window reset"),
                          ({"meters": [self.meter("session", 20, SESSION, resets_at=NOW - 1)]},
                           "no weekly meter"),
                          ({"meters": [self.meter("weekly_all", "bad")]}, "bad reading"),
                          ({"meters": [None]}, "bad reading"),
                          ({"meters": 1}, "bad reading"),
                          ({"meters": [self.meter("weekly_scoped", 30, None,
                                                  resets_at=NOW + WEEK, scope="Alpha")]},
                           "no shared week")):
            self.roundtrip(prov)
            self.assertEqual(self.view(NOW)[0], f"—  {why}")
            if why == "no shared week":
                self.assertEqual(self.view(NOW)[2], "Acme no shared week · Alpha 70% left")

        # A sole measured week with null duration still draws, and bad siblings never hide a week.
        self.roundtrip(self.ask([self.meter("gemini", 40, None, resets_at=NOW + 90000)], NOW))
        self.assertEqual(self.view(NOW)[0], "60% left")
        week = self.meter("weekly_all", 40, WEEK, resets_at=NOW + WEEK, pace=-10.0)
        for sibling in (self.meter("session", 20, SESSION, resets_at=NOW + 3600, pace="bad"),
                        self.meter("weekly_scoped", 20, WEEK, scope="Alpha", pace={}),
                        *(self.meter("sibling", 95, bad, resets_at=NOW + 3600)
                          for bad in (None, 0, -1, "bad", [], {"secs": WEEK}, True, False))):
            with self.subTest(sibling=sibling):
                self.roundtrip({"meters": [week, sibling], "fetched_at": NOW})
                cell, grid, detail = self.view(NOW)
                self.assertEqual((cell, "60% left" in grid, "resets " in detail),
                                 ("60% left", True, True))

        # Independent accounts: a 429 on default leaves the second account's bar intact.
        self.cfg["providers"]["acme"]["accounts"] = ["default", "second"]
        first = self.ask([self.meter("weekly_all", 90)], NOW)
        usage._patch("acme", usage._kept(first, self.ask([], NOW + 60, error="HTTP 429"), NOW + 60),
                     "default")
        usage._patch("acme", self.ask([self.meter("weekly_all", 25)], NOW + 60), "second")
        self.assertEqual(self.view(NOW + 1900, "Acme I")[0], "—  no reading yet")
        self.assertEqual(self.view(NOW + 60, "Acme II")[0], "75% left")

    def test_session_detail_shows_only_measured_windows(self):
        week = self.meter("weekly_all", 64)
        sess = self.meter("session", 25, SESSION)
        fresh = self.roundtrip(self.ask([week, sess], NOW))
        cell, grid, detail = self.view(NOW + 95)
        self.assertEqual((cell, "36% left" in grid, "5h 75% left" in detail),
                         ("36% left", True, True))

        # 429, confirmed logout, and a spent-week-only probe hide the unmeasured 5h session.
        failed = usage._kept(fresh, self.ask([], NOW + 60, error="unknown: HTTP 429"), NOW + 60)
        logged_out = usage._kept(
            fresh, self.ask([], NOW + 60, error="unknown: HTTP 401", auth_ok=(False, "expired")),
            NOW + 60)
        spent_week = usage._kept(fresh, self.ask([dict(week, used=100)], NOW + 60), NOW + 60)
        for case, row, at, want_cell in (
                ("429", failed, NOW + 1900, "—  no reading yet"),
                ("logout", logged_out, NOW + 95, "—  no login"),
                ("spent week only", spent_week, NOW + 95, "empty until ")):
            with self.subTest(case=case):
                saved = self.roundtrip(row)
                snap = copy.deepcopy(saved)
                self.assertIsNone(menu.session_window(saved, at))
                self.assertEqual(saved, snap)
                cell, _, detail = self.view(at)
                self.assertTrue(cell.startswith(want_cell), (case, cell))
                self.assertNotIn("5h ", detail)

        # A fresh probe with a measured 55%-left session replaces the old figure.
        self.roundtrip(self.ask([week, dict(sess, used=45)], NOW + 90))
        cell, grid, detail = self.view(NOW + 95)
        self.assertEqual((cell, "36% left" in grid, "5h 55% left" in detail, "5h 75% left" in detail),
                         ("36% left", True, True, False))

        # A genuinely measured spent session keeps its reset time while hiding the retained week.
        spent_reset = NOW + 3600
        spent_session = self.roundtrip(usage._kept(
            fresh, self.ask([self.meter("session", 100, SESSION, resets_at=spent_reset)], NOW + 90),
            NOW + 90))
        self.assertEqual(menu.session_window(spent_session, NOW + 95)["used"], 100)
        want_until = time.strftime("%H:%M", time.gmtime(spent_reset))
        cell, _, detail = self.view(NOW + 95)
        self.assertEqual((cell, detail),
                         ("—  no weekly meter", f"Acme no weekly meter · 5h spent until {want_until}"))

        # Multiple current 5h windows pick the furthest along among visible ones only.
        self.roundtrip({"meters": [
            week,
            self.meter("session_a", 25, SESSION, resets_at=NOW + SESSION),
            self.meter("session_b", 60, SESSION, resets_at=NOW + SESSION),
            self.meter("session_old", 90, SESSION, resets_at=NOW + SESSION, retained=True),
        ], "fetched_at": NOW})
        self.assertIn("5h 40% left", self.view(NOW + 95)[2])
        self.roundtrip({"meters": [
            week,
            self.meter("session_a", 45, SESSION, resets_at=NOW + SESSION),
            self.meter("session_b", 100, SESSION, resets_at=spent_reset),
        ], "fetched_at": NOW})
        self.assertIn(f"5h spent until {want_until}", self.view(NOW + 95)[2])

        # A scoped 5h session stays session-only; weekly selection and scoped notes ignore 5h meters.
        self.roundtrip(self.ask([
            week, self.meter("session", 45, SESSION, resets_at=NOW + SESSION, scope="Alpha"),
        ], NOW + 90))
        cell, _, detail = self.view(NOW + 95)
        self.assertEqual((cell, "5h 55% left" in detail, "Alpha" in detail),
                         ("36% left", True, False))
        self.roundtrip(self.ask([
            self.meter("session", 45, SESSION, resets_at=NOW + SESSION, scope="Alpha"),
        ], NOW + 90))
        self.assertEqual(self.view(NOW + 95)[0], "—  no weekly meter")
        self.assertEqual(self.view(NOW + 95)[2], "Acme no weekly meter · 5h 55% left")

        # Malformed siblings and non-refusal timeout warnings keep a measured 5h session visible.
        self.roundtrip({"meters": [
            week,
            self.meter("session", 45, SESSION, resets_at=NOW + SESSION, pace="bad"),
            self.meter("bad", 95, [], resets_at=NOW + 3600, pace={}),
            None,
        ], "fetched_at": NOW, "error": "unknown: acme usage timed out after 30s"})
        cell, _, detail = self.view(NOW + 95)
        self.assertEqual((cell, "5h 55% left" in detail, "? acme usage timed out after 30s" in detail),
                         ("36% left", True, True))
        self.assertIsNone(menu.session_window(None, NOW + 95))
        self.assertIsNone(menu.session_window({"meters": 1}, NOW + 95))

    def test_credit_after_weekly_turn(self):
        """Only a balance the last probe read is shown, and none once the subscription ended."""
        first = self.ask([self.meter("weekly_all", 90)], NOW, credits=17, currency="USD")
        self.roundtrip(first)
        self.assertIn("$17 credits left", self.view(NOW)[2])
        for reply, want in (({"error": "unknown: HTTP 429"}, ""), ({"credits": 42}, "42 credits left"),
                            ({"credits": 17, "currency": "USD"}, "$17 credits left")):
            kept = usage._kept(first, self.ask([], NOW + 60, **reply), NOW + 60)
            for used, cell in ((0, want or "—  no reading yet"), (50, "50% left"),
                               (100, want or "empty until Thu 02:46")):
                with self.subTest(want=want, used=used):
                    self.roundtrip(kept)
                    if used:
                        usage.record_turn_meters(self.cfg, "acme", [self.meter("weekly_all", used)],
                                                 now=NOW + 120)
                    shown, _, detail = self.view(NOW + 120)
                    self.assertEqual((shown, want in detail, "credits" in detail), (cell, True, bool(want)))
            with patch.object(usage, "collect", return_value={"acme": usage._cached_provider("acme")}):
                usage.mark_exhausted(self.cfg, "acme", words="oauth_not_allowed_for_organization")
            self.assertEqual(self.view(NOW + 181)[::2], ("—  no reading yet", "Acme no reading yet"))
            self.assertNotIn("credits", self.rendered(usage._cached_provider("acme"), NOW + 181))

    def test_a_balance_read_alone_hides_the_week_before_it_and_so_does_its_failed_refresh(self):
        for before in {}, {"credits": 0}, {"credits": 17, "currency": "USD"}:
            for alone, said in ((42, "$42 credits left"), (0, "—  no reading yet")):
                with self.subTest(before=before, alone=alone):
                    row = self.ask([self.meter("weekly_all", 100)], NOW, **before)
                    row = self.roundtrip(usage._kept(
                        row, self.ask([], NOW + 60, credits=alone, currency="USD"), NOW + 60))
                    view = usage.display_reading(row, NOW + 60)
                    self.assertEqual((view["meters"], usage._taken(view), self.view(NOW + 60)[0]),
                                     ([], NOW + 60, said))
                    # So does such a row of an ak that kept no `windows_hidden`.
                    del row["windows_hidden"]
                    self.assertEqual(usage.display_reading(row, NOW + 60), {
                        k: v for k, v in view.items() if k != "windows_hidden"})
                    # A turn's week beside it shows, and goes with a balance nothing confirms.
                    usage.record_turn_meters(
                        self.cfg, "acme", [self.meter("weekly_all", 100)], now=NOW + 120)
                    row = usage._cached_provider("acme")
                    for at in NOW + 180, NOW + 240:
                        row = self.roundtrip(usage._kept(
                            row, self.ask([], at, error="unknown: HTTP 429"), at))
                        self.assertRegex(self.view(at)[0],
                                         "^—  no reading yet" if alone else "^empty until ")


if __name__ == "__main__":
    unittest.main()
