"""Python ak's half of tests/test_key_models_off_never_blocks_runs.py: on the home its `staged`
sets up, crux, its release in `models_off` and its company outside `companies`, is ready
(`usage.unready`), allowed to build and review (`staffing.pair_refusal`), marks its provider
(`usage.marked_providers`), and `matrix` defines none of `off`, `OFF`, `refuse_off`.  Offline.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_key_models_off_never_blocks_runs import staged
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import config, matrix, staffing, usage


class ModelsOffNeverBlocksRuns(unittest.TestCase):
    def test_no_helper_refuses_a_model_off_in_the_list_and_of_no_company_of_yours(self):
        with Home() as home:
            stored = staged(home)
            self.assertEqual(stored.code, 0, stored.out + stored.err)
            with patch.object(config, "HOME", home.path / ".agentkit"), \
                    patch.dict(os.environ, home.env, clear=True):
                cfg = config.load()
                providers = usage.readiness(cfg, usage.Readings())
                self.assertIsNone(usage.unready(cfg, "crux", providers))
                self.assertIsNone(staffing.pair_refusal(cfg, providers, ["crux"], reviewers=["crux"]))
                self.assertIn("openai", usage.marked_providers(cfg))
                self.assertFalse({n for n in ("off", "OFF", "refuse_off") if hasattr(matrix, n)})


if __name__ == "__main__":
    unittest.main()
