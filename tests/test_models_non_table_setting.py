"""A scalar setting under `[models]` never crashes `ak usage` or other model-table readers.

`config.load()` accepts non-table keys under `[models]` (such as `priority = 3`) alongside valid
`[models.*]` entries, so every reader of `[models]` skips non-table keys through
`config.model_entries(cfg)` rather than assuming every value under `[models]` is a dict.

Offline: a throwaway HOME with `fixtures/akbin.py` and in-memory configs.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home  # noqa: E402
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, menu, update, usage  # noqa: E402

BASE = ('[defaults]\norchestrator = "beta"\nworkers = ["beta"]\n\n'
        '[models.beta]\nharness = "claude"\nmodel = "beta"\neffort = "high"\n'
        'provider = "acme"\n\n[providers.acme]\nmode = "subscription"\n')
SETTING = "[models]\npriority = 3\n"


class ModelsNonTableSetting(Sandbox):
    def test_usage_cli_handles_scalar_under_models_in_either_order(self):
        for order, text in (("before model", SETTING + BASE),
                            ("after model", BASE + "\n" + SETTING)):
            with self.subTest(order), Home() as home:
                home.write(".agentkit/config.toml", text)
                as_json = home.ak("usage", "--json", timeout=10)
                self.assertEqual(as_json.code, 0, as_json.err)
                data = json.loads(as_json.out)
                self.assertIn("acme", data["providers"])
                as_table = home.ak("usage", timeout=10)
                self.assertEqual(as_table.code, 0, as_table.err)
                self.assertNotIn("Traceback", as_table.err)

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

        # _split_week, _gating_meters, _own_cap, _gate_flags, rows, render, scoped_notes, harnesses
        self.assertEqual(usage._split_week(cfg, "acme", prov)["gap"], 30)
        meters, _ = usage._gating_meters(cfg, "beta", {"acme": prov})
        self.assertEqual([m["name"] for m in meters], ["weekly_all"])
        self.assertTrue(usage._own_cap(cfg, "acme", scoped))
        flagged = usage._gate_flags({"acme": dict(prov)}, 1_000_000_000, cfg)
        self.assertTrue(flagged["acme"]["exhausted"])
        self.assertEqual(flagged["acme"]["gap"], 30)

        # Renderable config without the harness-less stub (which has no model_budget)
        clean = {**cfg, "models": {k: v for k, v in cfg["models"].items() if k != "stub"}}
        rendered = usage.render(clean, flagged, ["beta", "alpha"])
        self.assertIn("weekly_alpha", rendered)
        self.assertEqual(menu.scoped_notes(cfg, "acme", [week, scoped], week),
                         ([], ["Alpha 90%"]))
        self.assertEqual([h["name"] for h in update.harnesses(cfg)], ["claude"])


if __name__ == "__main__":
    unittest.main()
