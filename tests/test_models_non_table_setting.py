"""Model-table readers skip non-table keys and incomplete tables under `[models]`.

`config.model_entries(cfg)` filters `[models]` to its `[models.*]` dicts so callers across
config, usage, menu and update do not crash on scalar keys under `[models]`.

Offline: in-memory configs in a Sandbox.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, update, usage  # noqa: E402


class ModelsNonTableSetting(Sandbox):
    def test_readers_skip_non_table_keys_and_partial_tables_under_models(self):
        cfg = {
            "defaults": {"orchestrator": "beta", "workers": ["beta"]},
            "models": {
                "priority": 3,
                "draft": {"kept": "yes"},
                "stub": {"provider": "acme"},
                "beta": {"harness": "claude", "model": "beta", "effort": "high",
                         "provider": "acme"},
                "alpha": {"harness": "claude", "model": "alpha", "effort": "high",
                          "provider": "acme", "meter": "weekly_alpha"},
            },
            "providers": {"acme": {"mode": "subscription"}},
        }
        self.assertEqual(config.provider_harness(cfg, "acme"), ("claude", "beta"))
        self.assertEqual(set(config.model_entries(cfg)), {"draft", "stub", "beta", "alpha"})

        week = {"name": "weekly_all", "used": 40, "elapsed": 50, "resets_at": 2_000_000_000,
                "window_secs": 7 * 86400}
        scoped = {"name": "weekly_alpha", "used": 10, "elapsed": 50, "resets_at": 2_000_000_000,
                  "window_secs": 7 * 86400}
        prov = {"meters": [week, scoped], "exhausted_until": 2_000_000_000}

        self.assertEqual(usage._split_week(cfg, "acme", prov)["gap"], 30)
        meters, _ = usage._gating_meters(cfg, "beta", {"acme": prov})
        self.assertEqual([m["name"] for m in meters], ["weekly_all"])
        self.assertTrue(usage._own_cap(cfg, "acme", scoped))
        flagged = usage._gate_flags({"acme": dict(prov)}, 1_000_000_000, cfg)
        self.assertTrue(flagged["acme"]["exhausted"])
        self.assertEqual(flagged["acme"]["gap"], 30)

        clean = {**cfg, "models": {k: v for k, v in cfg["models"].items() if k != "stub"}}
        rendered = usage.render(clean, flagged, ["beta", "alpha"])
        self.assertIn("weekly_alpha", rendered)
        self.assertEqual(menu.scoped_notes(cfg, "acme", [week, scoped], week),
                         ([], ["Alpha 90%"]))
        self.assertEqual([h["name"] for h in update.harnesses(cfg)], ["claude"])


if __name__ == "__main__":
    unittest.main()
