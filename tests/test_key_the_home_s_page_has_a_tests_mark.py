"""The home's row on `c`, Machines has a `tests` mark after `builds`, on while the top of
config.toml's `work` holds `tests` (machines.work).  It is flipped and saved as `builds` is, each
mark leaving the other's word as it was (the owner, 30 Nov 2026: "Tests too, as last resort").

Black-box: AK_BIN runs under a terminal in a temporary HOME with an invented machine.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomesPageHasATestsMark(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, ["fable"], extra="[machines.acme-linux]\n")

    def listed(self, marks):
        self.term.wait(lambda screen: "config · machines" in screen
                       and f"› this one never answered – {marks}" in " ".join(screen.split())
                       and "esc back" in screen)

    def test_the_home_s_tests_are_switched_off_and_on_again(self):
        self.term = Terminal(self.home, size=(120, 40), env={"TERM": "xterm-256color"})
        self.term.open("Machines")
        self.listed("■ builds ■ tests")
        self.term.keys("Left", "Space")     # from the row's first word to the mark before it
        self.listed("■ builds □ tests")
        self.assertEqual(akconfig.read(self.home)["work"], ["turns"])

        self.term.keys("Left", "Space")
        self.listed("□ builds □ tests")
        self.assertEqual(akconfig.read(self.home)["work"], [])
        self.term.keys("Right", "Space")
        self.listed("□ builds ■ tests")
        self.assertEqual(akconfig.read(self.home)["work"], ["tests"])
        self.term.keys("Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
