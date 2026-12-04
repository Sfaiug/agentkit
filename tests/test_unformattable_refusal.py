"""A cached refusal outside the local calendar range stays parked without crashing ranking.

`model_exhausted` omits the clock timestamp when the refusal deadline cannot be formatted by
`time.localtime`, so login ranking reaches another usable login and callers still see the login
as parked rather than raising `OSError` / `OverflowError`.

Offline: in-memory configs and snapshots in a Sandbox.
"""

import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, contract, usage  # noqa: E402

NOW = 2_000_000_000
HUGE = (2**63 - 1, 1e308)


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
        for bad in HUGE:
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

    def test_contract_spent_until_ignores_unformattable_refusal_timestamp(self):
        snap = self.root / "snap.json"
        snap.write_text(json.dumps({"providers": {"acme": {**self.usable,
                                                           "exhausted_until": 2**63 - 1}}}))
        cfg = {"providers": {"acme": {}}, "models": self.cfg["models"]}
        with patch.object(usage.time, "time", return_value=NOW):
            self.assertEqual(contract.spent_until(cfg, "one", snap, self.root),
                             "acme unknown")


if __name__ == "__main__":
    unittest.main()
