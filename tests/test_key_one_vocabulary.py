"""Every list marks what is on, highlights its row and names its keys the same way, the owner's
ask of 10 Nov 2026 that ak feel like one app (docs/cli-design.md, Words and Keys): on `c` a mark
that is on is in the accent and one that is off dim, the orchestrator's build mark too, off while
it builds everything as no model is marked to.

Black-box: the program `AK_BIN` names in a terminal of 24-bit colour (tests/fixtures/akterm.py);
each cell judged by how it looks (tests/fixtures/aklooks.py), against the accent and the dim as
`c` draws them, so what holds is that every screen draws them alike, whatever the theme's colours.
Fails against /bin/false.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import look, plain, settled
from fixtures.akscreen import ENV
from fixtures.akterm import SERVER, Terminal

MODELS = {"mid": {"harness": "claude", "model": "acme-mid-5", "effort": "high"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "high"},
          "flash": {"harness": "codex", "model": "crux-flash-1", "effort": "high"}}

COLOUR = {**{name: value for name, value in ENV.items() if name != "NO_COLOR"},
          "COLORTERM": "truecolor"}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OneVocabulary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "acme-mid-5\tAcme Mid 5\tlow medium high xhigh max\n")
        fakes["codex"].answer("models", "bolt-3\tBolt 3\tlow medium high\ncrux-2\tCrux 2\tlow\n"
                                        "crux-flash-1\tCrux Flash 1\thigh\n")

    def walk(self, *steps):
        """The menu in colour, [defaults] running Acme Mid 5 and Crux Flash 1, opened on `c`, the
        accent, the dim and plain text read off it -- its highlight's `›` (terminal.highlight),
        its column heads and its header's `agentkit` -- then each (text, key) of `steps` pressed
        once the text shows."""
        akconfig.write(self.home, {name: MODELS[name] for name in ("mid", "bolt", "flash")},
                       orchestrator="mid", workers=["flash"])
        term = Terminal(self.home, size=(100, 40), env=COLOUR)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        shown = settled(term, "Your runs")
        self.accent, self.dim = look(shown, "›") - {"1"}, look(shown, "orchestrates", on="builds")
        self.plain = look(shown, "agentkit")
        self.assertTrue(self.accent and self.dim and self.accent != self.dim, shown)
        for wait, *keys in steps:
            term.wait(wait)
            term.keys(*keys)
        return term

    def test_c_draws_a_mark_that_is_on_in_the_accent_and_one_that_is_off_dim(self):
        # the highlight on Bolt 3, so no mark looked at is bold or the keys' lit one
        shown = settled(self.walk(("Your runs", "Down", "Down")), "› Bolt 3")    # past Codex
        self.assertEqual(look(shown, "■", on="Acme Mid 5"), self.accent)       # it orchestrates
        self.assertEqual(look(shown, "■", on="Crux Flash 1"), self.accent)     # it builds
        self.assertEqual(look(shown, "□", on="Crux Flash 1"), self.dim)

    def test_c_draws_the_build_mark_of_an_orchestrator_building_everything_off_dim(self):
        # Space on Crux Flash 1's builds mark lets the last executor go
        term = self.walk(("Your runs", "Down", "Down"), ("› Bolt 3", "Down"),
                         ("› Crux Flash 1", "Right"), ("› Crux Flash 1", "Space"))
        shown = settled(term, lambda text: any(
            "Crux Flash 1" in line and "□" in line for line in text.split("\n")))
        row = next(plain(line) for line in shown if "Acme Mid 5" in plain(line))
        self.assertEqual("".join(char for char in row if char in "●○■□"), "■□□", row)
        self.assertEqual(look(shown, "□", on="Acme Mid 5"), self.dim)      # its build mark


if __name__ == "__main__":
    unittest.main()
