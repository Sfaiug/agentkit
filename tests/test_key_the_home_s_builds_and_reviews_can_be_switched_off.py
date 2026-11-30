"""The home's page on `c`, Machines begins with its `builds and reviews` mark, on while the top
of config.toml's `work` holds `turns` (machines.work).  Space or Enter flips it as a listed
machine's mark is flipped and saves the top's `work`: off leaves `["tests"]` and the row `○ off`,
then dim when builds and reviews still run here; on leaves both words, tests too where the file
had them off, as the page has no mark of their own.  The home's `runs` mark on the Machines list
follows.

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

OFF = "runs here only when no other machine takes it"
SGR = r"((?:\x1b\[[0-9;]*m)+)"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomesBuildsAndReviewsCanBeSwitchedOff(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        self.config = akconfig.write(self.home, ["fable"], extra="[machines.acme-linux]\n")

    def listed(self, marks):
        return self.term.wait(lambda screen: "config · machines" in screen
                              and f"› this one {marks} home" in " ".join(screen.split())
                              and "esc back" in screen)

    def drawn_alike(self, _screen):
        """Whether `○` and the off row's words are drawn in one colour."""
        row = next((line for line in self.term.screen(colours=True).splitlines()
                    if OFF in line), "")
        found = [re.search(SGR + re.escape(text), row) for text in ("○", OFF)]
        return None not in found and found[0][1] == found[1][1]

    def flipped(self, shown, key="Space"):
        self.term.keys(key)
        return self.term.wait(lambda screen: "config · machines · this one" in screen
                              and f"› builds and reviews {shown}" in " ".join(screen.split()))

    def test_the_home_s_mark_is_switched_off_and_on_again(self):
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
        before = self.config.read_bytes()
        on = self.term.wait(lambda screen: "config · machines · this one" in screen
                            and "› builds and reviews ● on" in " ".join(screen.split())
                            and "esc back" in screen)
        flat = " ".join(on.split())
        self.assertLess(flat.index("builds and reviews"), flat.index("runs at once"))
        self.assertEqual(self.config.read_bytes(), before)

        off = self.flipped("○ off")
        self.assertIn(f"○ off {OFF}", " ".join(off.split()))
        cfg = akconfig.read(self.home)
        self.assertEqual(cfg["work"], ["tests"])
        self.assertNotIn("work", cfg["machines"]["acme-linux"])
        # its words as dim as the off mark once the highlight and the mark's flip are past
        self.term.keys("Down")
        self.term.wait("› runs at once")
        self.term.wait(self.drawn_alike)
        self.term.keys("Escape")
        self.listed("○ runs ● tests")

        self.term.keys("Enter")
        self.term.wait(lambda screen: "› builds and reviews ○ off" in " ".join(screen.split()))
        on = self.flipped("● on", "Enter")
        self.assertNotIn(OFF, on)
        self.assertEqual(akconfig.read(self.home)["work"], ["turns", "tests"])
        self.term.keys("Escape")
        self.listed("● runs ● tests")
        self.term.keys("Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)

    def test_on_takes_tests_too(self):
        akconfig.write(self.home, ["fable"], settings={"work": []})
        self.term = Terminal(self.home, page="config_machines", size=(120, 40),
                             env={"NO_COLOR": "1"})
        self.listed("○ runs ○ tests")
        self.term.keys("Enter")
        self.term.wait(lambda screen: "› builds and reviews ○ off" in " ".join(screen.split()))
        self.flipped("● on")
        self.assertEqual(akconfig.read(self.home)["work"], ["turns", "tests"])
        self.term.keys("Escape")
        self.listed("● runs ● tests")
        self.term.keys("Escape")
        self.assertEqual(self.term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
