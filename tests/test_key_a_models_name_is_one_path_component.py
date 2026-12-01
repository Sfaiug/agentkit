"""A model's name is one path component: config.load refuses one holding a '/' or a NUL.

A turn's folder carries its model's name (`reviewer-<model>`), and turns.py reads each folder
as one component of its round: `reviewer-lab/beta` would sit inside `reviewer-lab`, and no path
holds a NUL.  load refuses such a name in one line naming it, before the config offers its
table, and loads a name holding neither.

Offline: a throwaway HOME.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config  # noqa: E402

BETA = ('[models.beta]\nharness = "claude"\nmodel = "beta"\neffort = "high"\nprovider = "acme"\n\n'
        '[providers.acme]\nmode = "subscription"\n')


class OnePathComponent(Sandbox):
    def holding(self, name, provider="acme"):
        """The config file with beta and a model called `name` on `provider`."""
        (config.HOME / config.CONFIG_NAME).write_text(
            f'{BETA}\n[models.{json.dumps(name)}]\nharness = "claude"\nmodel = "beta"\n'
            f'effort = "high"\nprovider = "{provider}"\n')

    def test_load_refuses_a_name_holding_a_slash_or_a_nul_in_one_line_naming_it(self):
        # zeta has no table: the name is refused before an add offers it
        for name in ("beta/", "lab/beta", "be\0ta"):
            for provider in ("acme", "zeta"):
                with self.subTest(name=name, provider=provider):
                    self.holding(name, provider)
                    with self.assertRaises(config.Error) as refused:
                        config.load()
                    self.assertEqual(str(refused.exception),
                                     f"{config.HOME / config.CONFIG_NAME}: [models.{name!r}] "
                                     "needs another name: a name may not hold '/' or a NUL")

    def test_load_takes_a_name_holding_neither(self):
        for name in ("lab-beta", "lab\\beta", "lab.beta"):
            with self.subTest(name):
                self.holding(name)
                self.assertIn(name, config.offered(config.load()))


if __name__ == "__main__":
    unittest.main()
