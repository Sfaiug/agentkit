"""The home's page on `c`, Machines has a `tests` mark after `builds and reviews`, on while the
top of config.toml's `work` holds `tests` (machines.work), else `○ off` and dim words: tests
run here only when no other machine takes them.  It is flipped and saved as `builds and reviews`
is, each mark leaving the other's word as it was, and the home's `tests` mark on the Machines
list follows (the owner, 30 Nov 2026: "Tests too, as last resort").

Black-box: AK_BIN runs under a terminal in a temporary HOME with an invented machine.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

OFF = "run here only when no other machine takes them"
SGR = r"((?:\x1b\[[0-9;]*m)+)"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomesPageHasATestsMark(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, ["fable"], extra="[machines.acme-linux]\n")

    def listed(self, marks):
        self.term.wait(lambda screen: "config · machines" in screen
                       and f"› this one {marks} home" in " ".join(screen.split())
                       and "esc back" in screen)

    def on_row(self, row):
        return self.term.wait(lambda screen: "config · machines · this one" in screen
                              and f"› {row}" in " ".join(screen.split()))

    def drawn_alike(self, _screen):
        """Whether `○` and the off row's words are drawn in one colour."""
        row = next((line for line in self.term.screen(colours=True).splitlines()
                    if OFF in line), "")
        # the mark drawn padded, ` ○ ` (terminal.toggle)
        found = [re.search(SGR + " ?" + re.escape(text), row) for text in ("○", OFF)]
        return None not in found and found[0][1] == found[1][1]

    def test_the_home_s_tests_are_switched_off_and_on_again(self):
        self.term = Terminal(self.home, "attach", "--overlay", size=(120, 40),
                             env={"TERM": "xterm-256color"})
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(lambda screen: "agentkit · config " in screen and "Machines" in screen
                       and "esc back" in screen)
        self.term.keys(*(["Down"] * 5))       # one model, then the fifth config row
        self.term.wait("› Machines")
        self.term.keys("Enter")
        self.listed("● runs ● tests")
        self.term.keys("Enter")
        flat = " ".join(self.on_row("builds and reviews ● on").split())
        self.assertIn("tests ● on", flat)
        self.assertLess(flat.index("builds and reviews"), flat.index("tests ● on"))
        self.assertLess(flat.index("tests ● on"), flat.index("runs at once"))

        self.term.keys("Down")
        self.on_row("tests ● on")
        self.term.keys("Space")
        self.on_row(f"tests ○ off {OFF}")
        self.assertEqual(akconfig.read(self.home)["work"], ["turns"])
        # its words as dim as the off mark once the highlight and the mark's flip are past
        self.term.keys("Up")
        self.on_row("builds and reviews ● on")
        self.term.wait(self.drawn_alike)
        self.term.keys("Escape")
        self.listed("● runs ○ tests")

        self.term.keys("Enter")
        self.on_row("builds and reviews ● on")
        self.term.keys("Space")
        self.on_row("builds and reviews ○ off")
        self.assertEqual(akconfig.read(self.home)["work"], [])
        self.term.keys("Down", "Space")
        self.on_row("tests ● on")
        self.assertEqual(akconfig.read(self.home)["work"], ["tests"])
        self.term.keys("Escape")
        self.listed("○ runs ● tests")
        self.term.keys("Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
