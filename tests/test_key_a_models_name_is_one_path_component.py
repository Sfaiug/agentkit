"""A model's name is one path component: the config refuses one holding a '/' or a NUL.

A turn's folder carries its model's name (`reviewer-<model>`), and turns.py reads each folder
as one component of its round: `reviewer-lab/beta` would sit inside `reviewer-lab`, and no path
holds a NUL.  A command reading the config refuses such a name, exit 2 and one line naming it,
before the config offers its table, and takes a name holding neither.  Black-box: the program
`AK_BIN` names runs from outside through tests/fixtures/akbin.py, on the board fixture, so no
board is asked over the network.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home  # noqa: E402
from fixtures.akboards import ENV, boards  # noqa: E402

ACME = '[providers.acme]\nmode = "subscription"\n'
BETA = ('[models.beta]\nharness = "claude"\nmodel = "beta"\neffort = "high"\nprovider = "acme"\n\n'
        + ACME)


class OnePathComponent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.home.write(".agentkit/state/boards.json", boards())
        cls.config = cls.home.path / ".agentkit" / "config.toml"

    def models(self, name, provider="acme", beside=BETA):
        """`ak models --json` on a config with `beside` and a model called `name` on
        `provider`."""
        self.config.write_text(
            f'{beside}\n[models.{json.dumps(name)}]\nharness = "claude"\nmodel = "beta"\n'
            f'effort = "high"\nprovider = "{provider}"\n')
        return self.home.ak("models", "--json", env=ENV)

    def test_a_name_holding_a_slash_or_a_nul_is_refused_in_one_line_naming_it(self):
        # zeta has no table: the name is refused before an add offers it, the last case with
        # no model offered at all
        for name in ("beta/", "lab/beta", "be\0ta"):
            for provider, beside in (("acme", BETA), ("zeta", BETA), ("zeta", ACME)):
                with self.subTest(name=name, provider=provider, beside=beside):
                    done = self.models(name, provider, beside)
                    self.assertEqual((done.code, done.err),
                                     (2, f"ak models: {self.config}: [models.{name!r}] needs "
                                         "another name: a name may not hold '/' or a NUL\n"))

    def test_a_name_holding_neither_is_taken(self):
        for name in ("lab-beta", "lab\\beta", "lab.beta"):
            with self.subTest(name):
                done = self.models(name)
                self.assertEqual(done.code, 0, done.err)
                self.assertIn(name, json.loads(done.out)["live"])


if __name__ == "__main__":
    unittest.main()
