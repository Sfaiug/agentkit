"""Python ak's half of tests/test_key_models_single_source_of_truth.py: on the home its `staged`
sets up, `config.load` accepts leftover list and non-list `companies`/`models_off`, configured
models pass `usage.unready`, `staffing.pair_refusal` and `usage.marked_providers`,
`config.remove_model` turns a model off, and `matrix` defines none of the removed symbols.
Offline.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_single_source_of_truth import GONE, staged
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import config, matrix, staffing, usage


class ModelsSingleSourceOfTruth(unittest.TestCase):
    def test_helpers_ignore_leftover_keys_and_remove_model_turns_it_off(self):
        for settings in ({"companies": ["Other"], "models_off": ["acme-one"]},
                         {"companies": 3, "models_off": "acme-one"}):
            with self.subTest(settings=settings), Home() as home:
                shown = staged(home, settings=settings)
                self.assertEqual(shown.code, 0, shown.out + shown.err)
                with patch.object(config, "HOME", home.path / ".agentkit"), \
                        patch.dict(os.environ, home.env, clear=True):
                    cfg = config.load()
                    providers = usage.readiness(cfg, usage.Readings())
                    self.assertIsNone(usage.unready(cfg, "acme-one", providers))
                    self.assertIsNone(staffing.pair_refusal(
                        cfg, providers, ["acme-one"], reviewers=["bolt-two"]))
                    self.assertIn("acme", usage.marked_providers(cfg))

                    cfg["defaults"]["orchestrator"] = "bolt-two"
                    config.remove_model(cfg, "acme-one")
                    config.save(cfg, cfg["defaults"])
                    reloaded = config.load()
                    self.assertNotIn("acme-one", reloaded["models"])
                    self.assertNotIn("acme", usage.marked_providers(reloaded))
                    with self.assertRaises(config.Error):
                        usage.unready(reloaded, "acme-one", providers)
                    with self.assertRaises(config.Error):
                        staffing.pair_refusal(
                            reloaded, providers, ["acme-one"], reviewers=["acme-one"])
                seat = home.ak("orch", "fix-api", "--model", "acme-one", "--dry-run", env=ENV)
                self.assertNotEqual(seat.code, 0)
        self.assertFalse({name for name in GONE if hasattr(matrix, name)})


if __name__ == "__main__":
    unittest.main()
