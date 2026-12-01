"""A scalar setting under `[models]` never breaks `ak usage`.

`config.toml` may hold a non-table key under `[models]` (such as `priority = 3`) before or
after `[models.*]` tables.  `ak usage --json` and `ak usage` ignore non-table keys when finding
each provider's harness, deriving split-week gaps, and listing a provider's models.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py, on the
meter fixture (tests/fixtures/meters.py); this test fails against `/bin/false`.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import meters
from fixtures.akbin import Home

BASE = ('[defaults]\norchestrator = "beta"\nworkers = ["beta"]\n\n'
        '[models.beta]\nharness = "echo"\nmodel = "beta"\neffort = "high"\n'
        'provider = "acme"\n\n[providers.acme]\nmode = "subscription"\n')
ALPHA = ('[models.alpha]\nharness = "echo"\nmodel = "alpha"\neffort = "high"\n'
         'provider = "acme"\nmeter = "weekly_alpha"\n')
SETTING = "[models]\npriority = 3\n"


class UsageIgnoresModelsScalar(unittest.TestCase):
    def test_usage_json_and_table_ignore_scalar_under_models_in_either_order(self):
        for order, text in (("before model", SETTING + BASE),
                            ("after model", BASE + "\n" + SETTING)):
            with self.subTest(order), Home() as home:
                meter = meters.install(home)
                meter.week("acme", used=40)
                home.write(".agentkit/config.toml", text)

                as_json = home.ak("usage", "--json", timeout=10)
                self.assertEqual(as_json.code, 0, as_json.err)
                self.assertEqual(as_json.err, "")
                data = json.loads(as_json.out)
                self.assertEqual(data["pick_order"], ["beta"])
                self.assertEqual(data["providers"]["acme"]["meters"][0]["used"], 40)

                as_table = home.ak("usage", timeout=10)
                self.assertEqual(as_table.code, 0, as_table.err)
                self.assertEqual(as_table.err, "")
                self.assertEqual(meters.cell(as_table.out, "Acme", "model(s)"), "beta")
                self.assertEqual(meters.cell(as_table.out, "Acme", "left"), "60%")

    def test_split_week_ignores_scalar_under_models(self):
        for order, text in (("before models", SETTING + BASE + "\n" + ALPHA),
                            ("after models", BASE + "\n" + ALPHA + "\n" + SETTING)):
            with self.subTest(order), Home() as home:
                meter = meters.install(home)
                (meter.dir / "acme.default.usage.json").write_text(json.dumps({
                    "meters": [
                        {"name": "weekly_all", "used": 40, "resets_at": meter.resets_at,
                         "window_secs": meters.WEEK},
                        {"name": "weekly_alpha", "used": 10, "resets_at": meter.resets_at,
                         "window_secs": meters.WEEK},
                    ],
                    "error": None,
                }))
                home.write(".agentkit/config.toml", text)

                as_json = home.ak("usage", "--json", timeout=10)
                self.assertEqual(as_json.code, 0, as_json.err)
                data = json.loads(as_json.out)
                self.assertEqual(data["providers"]["acme"]["gap"], 30)

                as_table = home.ak("usage", timeout=10)
                self.assertEqual(as_table.code, 0, as_table.err)
                self.assertEqual(meters.cell(as_table.out, "Acme", "model(s)"), "beta, alpha")
                self.assertIn("weekly_alpha 90% left, gap 30", as_table.out)


if __name__ == "__main__":
    unittest.main()
