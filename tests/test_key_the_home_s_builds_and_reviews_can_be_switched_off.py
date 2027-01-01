"""The home's row on `c`, Machines has a `builds` mark, on while the top of config.toml's `work`
holds `turns` (machines.work).  Space flips it as a listed machine's mark is flipped and saves the
top's `work`: off leaves `["tests"]`; on adds `turns` alone, leaving tests as they were.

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
class TheHomesBuildsAndReviewsCanBeSwitchedOff(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        self.config = akconfig.write(self.home, ["fable"], extra="[machines.acme-linux]\n")

    def listed(self, marks):
        return self.term.wait(lambda screen: "config · machines" in screen
                              and f"› this one never answered – {marks}" in " ".join(screen.split())
                              and "esc back" in screen)

    def test_the_home_s_mark_is_switched_off_and_on_again(self):
        self.term = Terminal(self.home, size=(120, 40), env={"TERM": "xterm-256color"})
        self.term.open("Machines")
        self.listed("■ builds ■ tests")
        before = self.config.read_bytes()
        self.term.keys("Left", "Left")      # from the row's first word to the marks before it
        self.term.wait("␣ mark")
        self.assertEqual(self.config.read_bytes(), before)

        self.term.keys("Space")
        self.listed("□ builds ■ tests")
        cfg = akconfig.read(self.home)
        self.assertEqual(cfg["work"], ["tests"])
        self.assertNotIn("work", cfg["machines"]["acme-linux"])

        self.term.keys("Space")
        self.listed("■ builds ■ tests")
        self.assertEqual(akconfig.read(self.home)["work"], ["turns", "tests"])
        self.term.keys("Escape", "Escape", "Escape")
        self.assertEqual(self.term.exit_code(), 0)

    def test_on_leaves_tests_as_they_were(self):
        akconfig.write(self.home, ["fable"], settings={"work": []})
        self.term = Terminal(self.home, page="config_machines", size=(120, 40),
                             env={"NO_COLOR": "1"})
        self.listed("□ builds □ tests")
        self.term.keys("Left", "Left", "Space")
        self.listed("[■ builds] □ tests")
        self.assertEqual(akconfig.read(self.home)["work"], ["turns"])
        self.term.keys("Escape")
        self.assertEqual(self.term.exit_code(), 0)


if __name__ == "__main__":
    unittest.main()
