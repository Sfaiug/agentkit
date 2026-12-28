"""`c` lists `Continue after safety pause`, off until the owner turns it on, flipped in place.

The owner, 21 Dec 2026: "I actually wanted to be off for now".  Black-box: `AK_BIN`'s `c` in a
tmux terminal (tests/fixtures/akterm.py), judged by what it shows and config.toml.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

ROW = "Continue after safety pause"
NOTE = "On, ak declines a safety pause's model switch and the seat continues; off, it waits for"
REFUSED = r"~/\.agentkit/config\.toml: continue_safety_pause must be true or false"


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]


def shows(*patterns):
    """A screen with a line matching each of `patterns`, its key line naming Space's mark."""
    return lambda screen: all(any(re.fullmatch(pattern, line) for line in lines(screen))
                              for pattern in patterns) and "␣ mark" in screen


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ContinueSafetyPauseSetting(unittest.TestCase):
    def c(self, size, settings=None):
        """`c` in a terminal of `size` over a config.toml of top-level `settings`, on the row."""
        self.home = Home()
        self.addCleanup(self.home.close)
        self.path = akconfig.write(self.home, {"alpha": "claude"}, settings=settings)
        fakeadapter.install(self.home, claude="pass")
        term = Terminal(self.home, size=size, env={"NO_COLOR": "1"})
        term.wait("esc leave")
        term.keys("c")
        # git's answer landed, where a page is tall enough to say it: only a key changes the screen
        screen = term.wait(lambda now: "› Alpha" in now and ("Version " in now or size[1] < 40))
        # a key at a time, as a row taller than the page turns its pages before ↓ leaves it
        for _ in range(16):
            if any(line.startswith(f"› {ROW} ") for line in lines(screen)):
                return term
            term.keys("Down")
            screen = term.wait(lambda now, was=lines(screen)[1:]: lines(now)[1:] != was)
        self.fail(f"↓ never reached {ROW}:\n{screen}")

    def test_the_row_is_off_until_flipped_and_each_flip_is_written_at_once(self):
        term = self.c((100, 40))
        term.wait(shows(rf"› {ROW} +○ off", rf"    {re.escape(NOTE)} you\."))
        self.assertNotIn("continue_safety_pause", self.path.read_text())
        term.keys("Space")
        term.wait(shows(rf"› {ROW} +● on"))
        self.assertRegex(self.path.read_text(), r"(?m)^continue_safety_pause = true$")
        term.keys("Enter")
        term.wait(shows(rf"› {ROW} +○ off"))
        self.assertIs(akconfig.read(self.home)["continue_safety_pause"], False)

    def test_the_label_stays_over_the_lines_under_the_row_and_says_a_flip_there(self):
        term = self.c((40, 11))     # too short for the row whole: ↓ turns to the lines under it
        term.wait(shows(rf"› {ROW} +○ off"))
        term.keys("Down", "Down")
        term.wait(lambda screen: "waits for you." in screen and "○ off" in screen)
        term.keys("Space")
        term.wait(shows(rf"› {ROW} +● on"))
        self.assertIs(akconfig.read(self.home)["continue_safety_pause"], True)

    def test_any_other_value_is_refused_by_its_key_and_space_writes_nothing(self):
        for value in ("true", "yes", 1, [True]):
            with self.subTest(value=value):
                term = self.c((100, 40), {"continue_safety_pause": value})
                term.wait(shows(rf"› {ROW} +{REFUSED}"))
                before = self.path.read_bytes()
                term.keys("Space")      # said under the rows, as the row says it
                term.wait(shows(rf"› {ROW} +{REFUSED}", rf"  {REFUSED}"))
                self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
