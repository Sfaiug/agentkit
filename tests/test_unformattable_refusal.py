"""A cached refusal outside the local calendar range stays parked without crashing ranking.

`model_exhausted` omits the clock timestamp when the refusal deadline cannot be formatted by
`time.localtime`/`time.strftime`, so login ranking reaches another usable login and callers still
see the login as parked rather than raising `OSError` / `OverflowError`.  `contract.spent_until`
takes the latest gate before formatting so an earlier gate never masks a later unformattable one.

Offline: in-memory configs and snapshots in a Sandbox.
"""

from contextlib import ExitStack, nullcontext
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, contract, orch, usage, watch  # noqa: E402

NOW = 2_000_000_000
UTC_MAX_STRFTIME = 67_767_976_233_532_799
HUGE = (UTC_MAX_STRFTIME + 1, 2**63 - 1, 1e308)


class UnformattableRefusal(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg = {
            "providers": {"acme": {"accounts": ["default", "spare"]}},
            "models": {
                "one": {"provider": "acme", "harness": "claude",
                        "effort": "high", "model": "one"},
            },
        }
        self.week = {"name": "weekly_all", "used": 10, "window_secs": 604800,
                     "resets_at": NOW + 86400}
        self.usable = {"meters": [self.week]}

    def test_ranking_reaches_usable_spare_past_unformattable_refusal(self):
        for bad in (UTC_MAX_STRFTIME, *HUGE):
            parked = {**self.usable, "exhausted_until": bad}
            readings = {"acme": {**self.usable,
                                 "accounts": {"default": parked, "spare": self.usable}}}
            with patch.object(config, "active_session", return_value=None), \
                    patch.object(usage.time, "time", return_value=NOW):
                order = usage.pick_order(self.cfg, readings, workers=["one"], quiet=True)
                self.assertEqual(order, ["one"])
                self.assertEqual(usage._login(self.cfg, "acme", "one", readings["acme"])[0],
                                 "spare")

    def test_unformattable_refusal_keeps_spare_parked_and_picks_usable_default(self):
        parked = {**self.usable, "exhausted_until": 2**63 - 1}
        readings = {"acme": {**self.usable,
                             "accounts": {"default": self.usable, "spare": parked}}}
        with patch.object(config, "active_session", return_value=None), \
                patch.object(usage.time, "time", return_value=NOW):
            self.assertEqual(usage.pick_order(self.cfg, readings, workers=["one"], quiet=True),
                             ["one"])
            self.assertEqual(usage._login(self.cfg, "acme", "one", readings["acme"])[0],
                             "default")

    def test_all_parked_names_soonest_formattable_return_or_omits_timestamp(self):
        soon = NOW + 1800
        parked_huge = {**self.usable, "exhausted_until": 2**63 - 1}
        parked_soon = {**self.usable, "exhausted_until": soon}
        mixed = {"acme": {**parked_huge,
                          "accounts": {"default": parked_huge, "spare": parked_soon}}}
        both_huge = {"acme": {**parked_huge,
                              "accounts": {"default": parked_huge, "spare": parked_huge}}}
        single = {"acme": parked_huge}
        with patch.object(config, "active_session", return_value=None), \
                patch.object(usage.time, "time", return_value=NOW):
            spent, why = usage.model_exhausted(self.cfg, "one", mixed)
            self.assertTrue(spent)
            self.assertIn(time.strftime("%Y-%m-%d %H:%M", time.localtime(soon)), why)

            for reading in (both_huge, single):
                spent, why = usage.model_exhausted(self.cfg, "one", reading)
                self.assertEqual((spent, why), (True, "acme ran dry; nothing is picked on it"))
                self.assertEqual(usage.pick_order(self.cfg, reading, workers=["one"], quiet=True),
                                 [])

    def test_strftime_year_boundary_preserves_exact_int_and_guards_next_second(self):
        snap = self.root / "snap.json"
        cfg = {"providers": {"acme": {}}, "models": self.cfg["models"]}
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "UTC"}), \
                patch.object(config, "active_session", return_value=None), \
                patch.object(usage.time, "time", return_value=NOW):
            time.tzset()
            exact = time.strftime("%Y-%m-%d %H:%M", time.localtime(UTC_MAX_STRFTIME))
            exact_full = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(UTC_MAX_STRFTIME))

            spent, why = usage.model_exhausted(
                cfg, "one", {"acme": {**self.usable, "exhausted_until": UTC_MAX_STRFTIME}})
            self.assertEqual((spent, why),
                             (True, f"acme ran dry; nothing is picked on it until {exact}"))

            spent, why = usage.model_exhausted(
                cfg, "one", {"acme": {**self.usable, "exhausted_until": UTC_MAX_STRFTIME + 1}})
            self.assertEqual((spent, why), (True, "acme ran dry; nothing is picked on it"))

            for deadline, expected in ((UTC_MAX_STRFTIME, f"acme {exact_full}"),
                                       (UTC_MAX_STRFTIME + 1, "acme unknown")):
                meter = {**self.week, "used": 100, "exhausted": True, "resets_at": deadline}
                snap.write_text(json.dumps({"providers": {"acme": {"meters": [meter]}}}))
                self.assertEqual(contract.spent_until(cfg, "one", snap, self.root), expected)

    def test_contract_spent_until_uses_latest_gate_before_formatting(self):
        snap = self.root / "snap.json"
        cfg = {"providers": {"acme": {}}, "models": self.cfg["models"]}
        short, huge = NOW + 86400, 2**63 - 1
        with patch.object(usage.time, "time", return_value=NOW):
            snap.write_text(json.dumps({"providers": {"acme": {**self.usable,
                                                               "exhausted_until": huge}}}))
            self.assertEqual(contract.spent_until(cfg, "one", snap, self.root), "acme unknown")

            for reset, refusal in ((short, huge), (huge, short)):
                meter = {**self.week, "used": 100, "exhausted": True, "resets_at": reset}
                record = {"meters": [meter], "exhausted_until": refusal}
                snap.write_text(json.dumps({"providers": {"acme": record}}))
                self.assertEqual(contract.spent_until(cfg, "one", snap, self.root), "acme unknown")

    def test_back_at_picks_latest_gate_before_formatting_in_exclusion_and_seat_wait(self):
        earlier, actual = NOW + 1800, NOW + 3600
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "UTC"}), \
                patch.object(config, "active_session", return_value=None), \
                patch.object(usage.time, "time", return_value=NOW):
            time.tzset()
            expected = ("acme ran dry; nothing is picked on it until "
                        + time.strftime("%Y-%m-%d %H:%M", time.localtime(actual)))
            spare = {"meters": [], "exhausted_until": actual}
            for bad in (UTC_MAX_STRFTIME + 1, 2**63 - 1):
                meter_bad = {**self.week, "used": 100, "resets_at": bad}
                meter_early = {**self.week, "used": 100, "resets_at": earlier}
                for default, kwargs in (
                    ({"meters": [meter_bad], "exhausted_until": earlier}, {}),
                    ({"meters": [meter_early], "exhausted_until": bad},
                     {"reading": {"acme": spare}}),
                ):
                    readings = {"acme": {**default,
                                         "accounts": {"default": default, "spare": spare}}}
                    self.assertEqual(usage.model_exhausted(self.cfg, "one", readings, **kwargs),
                                     (True, expected))

                both_blocked = {"meters": [meter_bad], "exhausted_until": earlier}
                readings = {"acme": {**both_blocked,
                                     "accounts": {"default": both_blocked, "spare": both_blocked}}}
                self.assertEqual(usage.model_exhausted(self.cfg, "one", readings),
                                 (True, "acme ran dry; nothing is picked on it"))

                default = {"meters": [meter_bad], "exhausted_until": earlier}
                readings = {"acme": {**default, "accounts": {"default": default, "spare": spare}}}
                seat = {"name": "fix-api"}
                record = {"orchestrator": "one", "account": "default"}
                live = {"state": "at_prompt", "opened_at": NOW - 60,
                        "usage_wait": {"since": NOW - 60, "continue": False}}
                mocks = [
                    (config, "session_records", {"fix-api": record}),
                    (orch, "find", seat), (orch, "resumable", True),
                    (usage, "collect", readings),
                    (watch, "seat_read", live), (watch, "seat_closed_by_owner", False),
                    (watch, "_turn_failure", ("", None, "")), (watch, "pane_text", "ready"),
                    (watch, "done_unprompted", False), (watch, "_turn_in_flight", (False, None)),
                    (watch, "limit_ended", None), (watch, "state_lock", nullcontext()),
                ]
                with ExitStack() as stack:
                    for module, attr, value in mocks:
                        stack.enter_context(patch.object(module, attr, return_value=value))
                    write = stack.enter_context(patch.object(watch, "seat_write"))
                    self.assertTrue(watch.seat_account(self.cfg, seat, "claude", "acme",
                                                       "ready", False, lambda _: None))
                    self.assertEqual(write.call_args.kwargs["usage_wait"]["until"], actual)

    def test_held_week_and_seat_wait_timezone_shift_handle_strftime_overflow(self):
        early, actual = NOW + 1800, NOW + 3600
        bad = UTC_MAX_STRFTIME + 1
        cfg = {
            "providers": {"acme": {"accounts": ["default", "spare"]}},
            "models": {
                "one": {"provider": "acme", "harness": "claude", "effort": "high", "model": "one"},
                "two": {"provider": "acme", "harness": "claude", "effort": "high", "model": "two"},
            },
        }
        week = {"name": "weekly_all", "used": 60, "window_secs": 604800, "resets_at": bad}
        cap = {"name": "weekly_scoped", "scope": "two", "used": 20, "held": 50,
               "window_secs": 604800, "resets_at": bad}
        spare = {"meters": [], "exhausted_until": actual}
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "UTC"}), \
                patch.object(config, "active_session", return_value=None), \
                patch.object(usage.time, "time", return_value=NOW):
            time.tzset()
            expected = ("acme ran dry; nothing is picked on it until "
                        + time.strftime("%Y-%m-%d %H:%M", time.localtime(actual)))
            for meters in ([dict(week, resets_at=None), cap],
                           [week, dict(cap, resets_at=None)],
                           [week, cap]):
                default = {"meters": meters, "exhausted_until": early}
                readings = {"acme": {**default, "accounts": {"default": default, "spare": spare}}}
                self.assertEqual(usage.model_exhausted(cfg, "one", readings), (True, expected))

            prior = 67_767_976_233_532_792
            meter = {"name": "weekly_all", "used": 100, "window_secs": 604800, "resets_at": prior}
            parked = {"meters": [meter], "exhausted_until": early}
            readings = {"acme": {**parked, "accounts": {"default": parked, "spare": parked}}}
            seat = {"name": "fix-api"}
            record = {"orchestrator": "one", "account": "default"}
            live = {"state": "at_prompt", "opened_at": NOW - 60,
                    "usage_wait": {"since": NOW - 60, "continue": False}}
            mocks = [
                (config, "session_records", {"fix-api": record}),
                (orch, "find", seat), (orch, "resumable", True),
                (usage, "collect", readings),
                (watch, "seat_read", live), (watch, "seat_closed_by_owner", False),
                (watch, "_turn_failure", ("", None, "")), (watch, "pane_text", "ready"),
                (watch, "done_unprompted", False), (watch, "_turn_in_flight", (False, None)),
                (watch, "limit_ended", None), (watch, "state_lock", nullcontext()),
            ]
            with ExitStack() as stack:
                for module, attr, value in mocks:
                    stack.enter_context(patch.object(module, attr, return_value=value))
                write = stack.enter_context(patch.object(watch, "seat_write"))
                self.assertTrue(watch.seat_account(self.cfg, seat, "claude", "acme",
                                                   "ready", False, lambda _: None))
                live["usage_wait"] = write.call_args.kwargs["usage_wait"]
                self.assertEqual(live["usage_wait"]["until"], prior)
                os.environ["TZ"] = "UTC-1"
                time.tzset()
                meter["resets_at"] = 2**63 - 1
                self.assertTrue(watch.seat_account(self.cfg, seat, "claude", "acme",
                                                   "ready", False, lambda _: None))
                self.assertEqual(write.call_args.kwargs["usage_wait"]["until"],
                                 NOW + usage.DRY_FOR)


if __name__ == "__main__":
    unittest.main()
