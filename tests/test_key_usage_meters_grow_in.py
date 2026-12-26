"""Usage meters on the ak screen grow in from empty as it opens.

Two logins in `state/usage.json`, one at 80% left and one `empty until …`, in a home with no
seat: with the motion clock held before `motion.GROW` has passed, the first login shows an `N`
under 80 and a bar shorter than at 80 while the second stands as on a settled screen; past
`motion.GROW`, the grid is a settled screen's, and returning from `c` does not start it again;
a reading landing mid-grow glides from the reading before; and at eight colours the first
screen says `80% left`.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its
clock held through `AK_MOTION_CLOCK` (tests/fixtures/clock.py), its harness faked
(tests/fixtures/fakeadapter.py).  Fails against `/bin/false`.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.measured import GLIDE, MovingMeters

GROW = 0.45                     # motion.GROW
OWN = re.compile(r"Claude I +([━╸─]+)  +(\d+)% left")


def filled(bar):
    """Filled length of `bar`, in half cells."""
    return 2 * bar.count("━") + bar.count("╸")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MetersGrowIn(MovingMeters, unittest.TestCase):
    DEFAULT_TWO = 0

    def test_meters_grow_in_from_empty_and_settle(self):
        home = self.home(80, 0)
        term = self.opened(home)
        # held at opening (before GROW): empty bar and 0% left, Claude II already `empty until`
        bar0, left0 = OWN.search(self.line(term)).groups()
        self.assertLess(int(left0), 80)
        self.assertIn("Claude II  empty until", self.line(term))
        # held part way through GROW: strictly under 80 and shorter than at 80
        self.at(home, 1000.0 + GROW / 2)
        shown = term.wait(lambda screen: (found := OWN.search(screen))
                          and 0 < int(found[2]) < 80, bound=10)
        bar, left = OWN.search(shown).groups()
        mid = self.line(term, colours=True)
        # past GROW: settled grid matches a fresh draw after returning from `c` (which does not
        # grow in again)
        self.at(home, 1000.0 + GROW + 0.05)
        term.wait(lambda _: "80% left" in self.line(term), bound=10)
        settled = self.line(term, colours=True)
        full_bar, full_left = OWN.search(self.line(term)).groups()
        self.assertEqual((full_bar, full_left), ("━" * 21 + "─" * 5, "80"))
        self.assertLess(filled(bar0), filled(full_bar))
        self.assertLess(filled(bar), filled(full_bar))
        self.assertEqual(mid[mid.index("Claude II"):], settled[settled.index("Claude II"):])

        term.keys("c")
        term.wait("esc back")
        term.keys("Escape")
        term.wait("esc leave")
        self.assertEqual(self.line(term, colours=True), settled)

    def test_a_reading_landing_mid_grow_glides_from_the_reading_before(self):
        home = self.home(80, 0)
        term = self.opened(home)
        self.at(home, 1000.0 + GROW / 2)
        term.wait(lambda screen: (found := OWN.search(screen)) and 0 < int(found[2]) < 80,
                  bound=10)
        self.read(home, 20, 0)
        self.drawn(term, "20% left")
        # gliding from 80 (the reading before) to 20: its first frame is at 80
        term.wait(lambda _: OWN.search(self.line(term))[2] == "80", bound=10)
        self.at(home, 1000.0 + GROW / 2 + GLIDE / 2)
        term.wait(lambda screen: (found := OWN.search(screen)) and 20 < int(found[2]) < 80,
                  bound=10)
        self.at(home, 1000.0 + GROW / 2 + GLIDE + 0.05)
        term.wait(lambda _: "20% left" in self.line(term), bound=10)

    def test_at_eight_colours_the_first_screen_says_80_left(self):
        home = self.home(80, 0)
        term = self.opened(home, env={"TERM": "xterm", "COLORTERM": ""})
        self.assertEqual(OWN.search(self.line(term)).groups(), ("━" * 21 + "─" * 5, "80"))
        self.assertIn("Claude II  empty until", self.line(term))


if __name__ == "__main__":
    unittest.main(verbosity=2)
