"""`ak usage` table, narrow cards, and meter ages follow `display_reading`; offline."""

import copy
import io
import json
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe, WEEK
from agentkit import history, terminal, usage


class SubscriptionReportWindows(SubscriptionProbe):
    def report(self, prov, now):
        snap = copy.deepcopy(prov)
        flagged = usage._gate_flags({"acme": copy.deepcopy(prov)}, now, self.cfg)
        with patch.object(usage, "_now", return_value=now), \
                patch.object(usage, "review_pair", return_value=None):
            row = dict(zip(usage.HEADERS, usage.rows(self.cfg, flagged)[0]))
            with patch.object(terminal, "width", return_value=170):
                wide = terminal.plain(usage.render(self.cfg, flagged, []))
            with patch.object(terminal, "width", return_value=40):
                card = terminal.plain(usage.render(self.cfg, flagged, []))
        self.assertEqual(prov, snap)
        return row, (wide, card)

    def assert_layouts(self, layouts, present=(), absent=()):
        for out in layouts:
            for needle in present:
                self.assertIn(needle, out)
            for needle in absent:
                self.assertNotIn(needle, out)

    def turn(self, meters, at):
        self.assertTrue(usage.record_turn_meters(self.cfg, "acme", meters, now=at))
        return usage._cached_provider("acme")

    def test_both_histories_hide_retained_week_keep_session_and_restore(self):
        week = self.meter("weekly_all", 64, WEEK, resets_at=NOW + WEEK)
        session = self.meter("session", 20, SESSION, resets_at=NOW + SESSION)
        want_reset = usage.reset_when(week, NOW)
        records = {}

        for kind in ("429", "spent-session"):
            with self.subTest(history=kind):
                first = self.roundtrip(self.ask([session, week], NOW))
                row, layouts = self.report(first, NOW)
                self.assertEqual((row["left"], row["session"], row["resets"]),
                                 ("36%", "80%", want_reset))
                self.assert_layouts(layouts, ("36%", "80%"))

                at = NOW + 60
                probe = (self.ask([], at, error="unknown: HTTP 429 from api.acme.test")
                         if kind == "429"
                         else self.ask([self.meter("session", 100, SESSION,
                                                   resets_at=NOW + SESSION)], at))
                mid = self.roundtrip(usage._kept(first, probe, at))
                row, layouts = self.report(mid, at)
                self.assertEqual((row["left"], row["resets"], row["week elapsed"],
                                  row["headroom"], row["budget"]),
                                 ("-", "-", "-", "-", "unknown"))
                self.assertEqual((row["session"], row["outlook"]),
                                 (("-", "unknown") if kind == "429" else ("0%", "exhausted")))
                self.assert_layouts(layouts, absent=("36%", want_reset, "as of"))

                turn_at = NOW + 120
                rec = self.turn([self.meter("session", 25, SESSION, resets_at=NOW + SESSION)],
                                turn_at)
                records[kind] = rec
                row, layouts = self.report(rec, turn_at)
                self.assertEqual((row["left"], row["resets"], row["week elapsed"], row["session"],
                                  row["headroom"], row["budget"], row["outlook"]),
                                 ("-", "-", "-", "75%", "-", "unknown", "unknown"))
                self.assert_layouts(layouts, ("75%",), ("36%", want_reset, "as of"))

                aged_at = turn_at + 2400
                want_age = time.strftime("as of %H:%M", time.gmtime(turn_at))
                row, layouts = self.report(rec, aged_at)
                self.assertEqual((row["left"], row["session"]), ("-", "75%"))
                self.assert_layouts(layouts, (f"note: Acme {want_age}",), ("36%",))

                after = NOW + SESSION + 1
                for candidate in (rec, self.roundtrip(usage._without_past(rec, after, "the cache"))):
                    row, layouts = self.report(candidate, after)
                    self.assertEqual((row["left"], row["resets"], row["session"],
                                      row["budget"], row["outlook"]),
                                     ("-", "-", "-", "unknown", "unknown"))
                    self.assert_layouts(layouts, absent=("75%", "36%", "as of"))

                restored_at = after + 60
                restored_week = self.meter("weekly_all", 40, WEEK, resets_at=after + WEEK)
                restored = self.turn([restored_week], restored_at)
                row, layouts = self.report(restored, restored_at)
                self.assertEqual((row["left"], row["resets"], row["session"], row["headroom"]),
                                 ("60%", usage.reset_when(restored_week, restored_at), "-", "0.6"))
                self.assert_layouts(layouts, ("60%",))

                again = self.roundtrip(usage._kept(
                    restored, self.ask([], restored_at + 60, error="unknown: HTTP 429"),
                    restored_at + 60))
                row, layouts = self.report(again, restored_at + 60)
                self.assertEqual((row["left"], row["resets"], row["session"], row["outlook"]),
                                 ("-", "-", "-", "unknown"))
                self.assert_layouts(layouts, absent=("60%", "as of"))

        self.assertEqual(records["429"], records["spent-session"])

    def test_normal_update_superseding_windows_and_adapter_cache_ages(self):
        week = self.meter("weekly_all", 64, WEEK, resets_at=NOW + WEEK)
        session = self.meter("session", 20, SESSION, resets_at=NOW + SESSION)
        self.roundtrip(self.ask([session, week], NOW))
        at = NOW + 2400
        updated = self.turn([self.meter("session", 25, SESSION, resets_at=NOW + SESSION)], at)
        row, layouts = self.report(updated, at)
        self.assertEqual((row["left"], row["session"]), ("36%", "75%"))
        old_age = time.strftime("as of %H:%M", time.gmtime(NOW))
        self.assert_layouts(layouts, ("36%", "75%", f"note: Acme {old_age}"))

        # Unrelated older monthly meter and superseded older windows never drive the age note.
        fresh = at + 60
        monthly = lambda used: self.meter("monthly", used, 30 * 86400, resets_at=NOW + 30 * 86400)
        for label, init, update, want_left, want_session in (
            ("unrelated monthly", [monthly(20), week, session],
             [self.meter("weekly_all", 64, WEEK, resets_at=NOW + WEEK),
              self.meter("session", 25, SESSION, resets_at=NOW + SESSION)], "36%", "75%"),
            ("superseded week", [self.meter("weekly_all", 40, WEEK, resets_at=NOW + WEEK),
                                 monthly(20)], [monthly(80)], "20%", "-"),
            ("superseded session", [self.meter("session_old", 10, SESSION, resets_at=NOW + SESSION),
                                    session],
             [self.meter("session", 25, SESSION, resets_at=NOW + SESSION)], "-", "75%"),
        ):
            with self.subTest(case=label):
                self.roundtrip(self.ask(init, NOW))
                row, layouts = self.report(self.turn(update, fresh), fresh)
                self.assertEqual((row["left"], row["session"]), (want_left, want_session))
                self.assert_layouts(layouts, absent=("as of",))

        # Real adapter cache ages (and undated caches) are preserved in both layouts.
        self.plugin.usage["strips_timestamp"] = True
        self.plugin.usage_extra = lambda out, data, state: out.__setitem__(
            "fetched_at", usage._number(data.get("measured_at")))
        cached_at = NOW + 500
        want_cache_age = time.strftime("as of %H:%M", time.gmtime(cached_at))
        cached = self.roundtrip(self.ask([week, session], NOW, measured_at=NOW))
        aged = self.roundtrip(usage._kept(
            cached, self.ask([self.meter("session", 100, SESSION, resets_at=NOW + SESSION)],
                             at, measured_at=cached_at), at))
        row, layouts = self.report(aged, at)
        self.assertEqual((row["left"], row["session"]), ("-", "0%"))
        self.assert_layouts(layouts, (f"note: Acme {want_cache_age}",))
        undated = self.roundtrip(usage._kept(
            cached, self.ask([self.meter("session", 100, SESSION, resets_at=NOW + SESSION)], at), at))
        self.assert_layouts(self.report(undated, at)[1], absent=("as of",))

    def test_scoped_cap_evidence_reserved_share_and_unchanged_pricing_and_json(self):
        self.cfg["money"] = {"currency": "USD", "paid": {"USD": {"acme": {"pro": 20}}}}
        self.cfg["defaults"] = {"workers": ["beta"], "reviewers": ["beta"]}
        week = self.meter("weekly_all", 58, WEEK, resets_at=NOW + WEEK)
        cap = self.meter("weekly_scoped", 100, WEEK, resets_at=NOW + WEEK, scope="Alpha", held=3)
        session = self.meter("session", 20, SESSION, resets_at=NOW + SESSION)
        want_reset = usage.reset_when(week, NOW)
        history.keep_readings([("acme", "default", "weekly_all", 0, NOW + WEEK, WEEK,
                                NOW - usage.MONTH - 60, "probe", "pro", None)])

        for extra in ({}, {"credits": 17, "currency": "USD"}):
            with self.subTest(credits=bool(extra)):
                first = self.roundtrip(self.ask([week, cap, session], NOW, plan="pro", **extra))
                row, layouts = self.report(first, NOW)
                self.assertEqual((row["left"], row["resets"]), ("42%", want_reset))
                self.assertNotIn(row["outlook"], ("exhausted", "on credits"))
                self.assertIn("$20", row["a month"])
                self.assertIn("no use read in a month", row["a month"])
                self.assert_layouts(layouts, ("kept for Alpha", "3%"))

                # Hidden exhausted private cap and hidden shared week leave no spent/credits or reserve.
                failed = self.roundtrip(usage._kept(
                    first, self.ask([], NOW + 60, error="unknown: HTTP 429"), NOW + 60))
                row, layouts = self.report(failed, NOW + 60)
                self.assertEqual((row["left"], row["resets"], row["outlook"]),
                                 ("-", "-", "unknown"))
                self.assertIn("no use read in a month", row["a month"])
                self.assert_layouts(layouts, absent=("kept for Alpha", want_reset, "42%"))

                # Raw worker choice and `--json` still read the original disk record.
                flagged = usage._gate_flags({"acme": copy.deepcopy(failed)}, NOW + 60, self.cfg)
                self.assertEqual(usage.pick_order(self.cfg, flagged, ["beta"], quiet=True), ["beta"])
                buf = io.StringIO()
                with redirect_stdout(buf), patch.object(usage.config, "load", return_value=self.cfg), \
                        patch.object(usage, "collect", return_value=flagged), \
                        patch.object(usage, "_now", return_value=NOW + 60):
                    self.assertEqual(usage.main(["--json"]), 0)
                raw_json = json.loads(buf.getvalue())["providers"]["acme"]
                self.assertEqual([m["used"] for m in raw_json["meters"]], [58, 100, 20])
                self.assertTrue(raw_json["no_use_read"])

                # Session-only turn still hides both weekly meters and never says spent/on credits.
                sess_rec = self.turn([self.meter("session", 25, SESSION, resets_at=NOW + SESSION)],
                                     NOW + 120)
                row, layouts = self.report(sess_rec, NOW + 120)
                self.assertEqual((row["left"], row["resets"], row["session"], row["outlook"]),
                                 ("-", "-", "75%", "unknown"))
                self.assert_layouts(layouts, absent=("kept for Alpha", want_reset))

                # Fresh shared week restores 42%, keeps the reserved 3%, and stays unspent/off credits.
                fresh_week = self.turn([self.meter("weekly_all", 58, WEEK, resets_at=NOW + WEEK)],
                                       NOW + 180)
                row, layouts = self.report(fresh_week, NOW + 180)
                self.assertEqual((row["left"], row["resets"]), ("42%", want_reset))
                self.assertNotIn(row["outlook"], ("exhausted", "on credits"))
                self.assert_layouts(layouts, ("kept for Alpha", "3%"), ("Acme: Alpha",))


if __name__ == "__main__":
    unittest.main()
