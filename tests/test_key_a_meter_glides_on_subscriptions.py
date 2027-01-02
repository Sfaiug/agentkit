"""A login's meter on `Subscriptions` glides to a new reading, as on `c` and the ak screen.

Two logins, the first holding a reset and highlighted, a new reading written to
`state/usage.json` under the open page.  The second's: before `motion.GLIDE` has passed, its
`N% left` is between the old reading and the new, its bar the length a page opened on that `N`
draws, the first's line as it was; once it has, its line is the one a page opened on the new
reading shows, and a key pressed half way through the next shows that at once.

Black-box as tests/test_key_a_meter_glides_on_config.py is: the program `AK_BIN` names, in a
person's terminal (tests/fixtures/akterm.py), its clock held through `AK_MOTION_CLOCK`, what the
pane is written read from tmux's `pipe-pane`.  Fails against `/bin/false`.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.measured import COLOURS, CSI, GLIDE, MovingMeters, after, measured_menu, pipe

FIRST = re.compile(r"Claude I .*?([━╸─]+) +(\d+)%")        # the login holding a reset
SECOND = re.compile(r"Claude II .*?([━╸─]+) +(\d+)%")
PAGE = "agentkit · config · subscriptions "
LABELS = ("Claude I", "Claude II")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MeterGlidesOnSubscriptions(MovingMeters, unittest.TestCase):
    def read(self, home, one, two=70):
        return MovingMeters.read(self, home, one, two, resets={"default": 1})

    def opened(self, home, size=(58, 40)):
        """`Subscriptions` up on the first login in a terminal, the menu's first probe landed,
        come up whole, its pane piped."""
        term = measured_menu(self, home, size=size, env=COLOURS)
        term.keys("c")
        term.wait("› Fable")
        term.keys("Down", "Down")       # past Your runs
        term.wait("› Subscriptions")
        term.keys("Enter")
        term.wait("› Claude I ")
        self.at(home, 1002.0)
        term.wait(lambda screen: PAGE in screen.splitlines()[0], bound=10)
        return pipe(self, home, term)

    def written(self, home, term, one, two, said):
        """`one` and `two` read, once a row written since says `said`: the byte they came at."""
        since = term.raw.stat().st_size if term.raw.exists() else 0
        self.read(home, one, two)
        after(self, term, said, since)
        return since

    def line(self, term, label, colours=False):
        found, = [line for line in term.screen(colours=True).splitlines()
                  if re.search(rf"{label} .*?[━╸─]+ +\d+%", CSI.sub("", line))]
        return found if colours else CSI.sub("", found)

    def between(self, term, meter, old, new):
        """`(bar, N)` of `meter` once its `N` is strictly between `old` and `new`."""
        shown = term.wait(lambda screen: (found := meter.search(screen))
                          and min(old, new) < int(found[2]) < max(old, new), bound=10)
        bar, left = meter.search(shown).groups()
        return bar, int(left)

    def glides(self, home, term, n, old, new, readings):
        """Login `n`, from 0, glides from `old` to `new` as `readings` are written at 1003, the
        other's line as it was: the byte they came at."""
        meter, label, other = (FIRST, *LABELS) if n == 0 else (SECOND, *LABELS[::-1])
        still, kept = (self.line(term, name, colours=True) for name in (label, other))
        self.at(home, 1003)
        since = self.written(home, term, *readings, f"{new}%")
        term.wait(lambda _: self.line(term, label, colours=True) == still, bound=10)
        self.at(home, 1003 + GLIDE / 2)
        bar, shown = self.between(term, meter, old, new)
        self.assertEqual(self.line(term, other, colours=True), kept)
        fresh = self.opened(self.home(*readings[:n], shown, *readings[n + 1:]))
        self.assertEqual(bar, meter.search(self.line(fresh, label))[1])
        self.at(home, 1003 + GLIDE + 0.05)
        term.wait(lambda _: f"{new}%" in self.line(term, label), bound=10)
        self.assertEqual(self.line(term, label, colours=True),
                         self.line(self.opened(self.home(*readings)), label, colours=True))
        return since

    def test_the_other_login_glides_and_a_key_shows_the_next_reading_at_once(self):
        home = self.home(20, 70)
        term = self.opened(home)
        self.glides(home, term, 1, 70, 30, (20, 30))
        self.at(home, 1005)
        self.written(home, term, 80, 90, "90%")     # both at once
        self.at(home, 1005 + GLIDE / 2)
        self.between(term, FIRST, 20, 80)
        self.between(term, SECOND, 30, 90)
        term.keys("Down")                           # half way: at once at the new reading
        term.wait(lambda screen: "› Claude II" in screen and SECOND.search(screen)[2] == "90",
                  bound=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
