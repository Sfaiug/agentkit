"""A usage meter on the `c` screen glides to a new reading, as on the ak screen.

A reading for one of two logins written to `state/usage.json` under the open `c` screen: before
`motion.GLIDE` has passed, its `N% left` is between the old reading and the new, its bar the
length a screen opened on that `N` draws, the other login's cell as it was; once it has, the
meters' line is the one a screen opened on the new reading shows.  The other's reading written
while the first glides glides too, a later frame showing both between their old readings and
their new; a key pressed half way shows the new reading at once; one `empty until …` counts up
from under its reading, and one that becomes empty shows `empty until …` in the first draw after.
One meter a line, at 26 columns, where the other's reading sizes every label, a line whose glide
is over is at rest while the other glides on; and a reading a short screen showed at once,
nothing moving there, stays as it is once the screen grows taller.

Black-box as tests/test_key_a_usage_meter_glides.py is: the program `AK_BIN` names, in a person's
terminal (tests/fixtures/akterm.py), its clock held through `AK_MOTION_CLOCK`, what the pane is
written read from tmux's `pipe-pane`.  Fails against `/bin/false`.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.measured import COLOURS, GLIDE, MovingMeters, measured_menu

OWN = re.compile(r"Claude I +([━╸─]+)  +(\d+)% left")         # the login whose reading moves
OTHER = re.compile(r"Claude II +([━╸─]+)  +(\d+)% left")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MeterGlidesOnConfig(MovingMeters, unittest.TestCase):
    def opened(self, home, size=(100, 40)):
        """`c` up in a terminal, come up whole, the menu's first probe landed, its pane piped."""
        term = measured_menu(self, home, size=size, env=COLOURS)
        term.keys("c")
        term.wait("› Fable")
        self.at(home, 1001.0)
        term.wait(lambda screen: "agentkit · config " in screen.splitlines()[0], bound=10)
        return self.pipe(home, term)

    def written(self, home, term, one, two=70, said=None):
        """`one` and `two` read: the rows from the first written since that says `said`, by
        default the first login's new reading, on."""
        since = term.raw.stat().st_size if term.raw.exists() else 0
        self.read(home, one, two)
        return self.after(term, said or (f"{one}% left" if one else "empty until"), since)

    def between(self, term, *meters):
        """`(bar, N)` of each `(meter, old, new)` once every `N` is strictly between the two."""
        def shown(screen):
            found = [meter.search(screen) for meter, _, _ in meters]
            return all(one and min(old, new) < int(one[2]) < max(old, new)
                       for one, (_, old, new) in zip(found, meters)) and found
        return [(one[1], int(one[2])) for one in shown(term.wait(shown, bound=10))]

    def test_a_new_reading_glides_there_the_other_s_too_and_a_key_ends_it(self):
        home = self.home(20)
        term = self.opened(home)
        still = self.line(term, colours=True)
        self.assertEqual(OWN.search(self.line(term)).groups(), ("━" * 5 + "─" * 21, "20"))
        self.written(home, term, 80)
        term.wait(lambda _: self.line(term, colours=True) == still, bound=10)  # its first frame
        self.at(home, 1001 + GLIDE / 2)
        (bar, shown), = self.between(term, (OWN, 20, 80))
        self.assertEqual(bar, OWN.search(self.line(self.opened(self.home(shown))))[1])
        now = self.line(term, colours=True)
        self.assertEqual(now[now.index("Claude II"):], still[still.index("Claude II"):])
        self.at(home, 1001 + GLIDE + 0.05)
        term.wait(lambda _: "80% left" in self.line(term), bound=10)
        self.assertEqual(self.line(term, colours=True),
                         self.line(self.opened(self.home(80)), colours=True))

        self.at(home, 1003)
        self.written(home, term, 30)
        self.at(home, 1003.2)
        self.between(term, (OWN, 30, 80))
        self.written(home, term, 30, 40, "40% left")    # the other's, as the first glides
        self.at(home, 1003.2 + GLIDE / 2)
        self.between(term, (OWN, 30, 80), (OTHER, 40, 70))
        term.keys("Down")                           # half way: at once at the new readings
        term.wait(lambda screen: "› Models" in screen and OWN.search(screen)[2] == "30"
                  and OTHER.search(screen)[2] == "40", bound=10)

    def test_one_empty_counts_up_from_under_its_reading_and_one_emptied_is_at_once(self):
        home = self.home(0)
        term = self.opened(home)
        self.assertIn("Claude I   empty until", self.line(term))
        self.written(home, term, 80)
        self.assertIn("Claude I   empty until", self.line(term))
        counted = []
        for moment in (1001.1, 1001.2):
            self.at(home, moment)
            counted.append(self.between(term, (OWN, max([0, *counted]), 80))[0][1])
        self.assertLess(counted[0], counted[1])
        self.at(home, 1001 + GLIDE + 0.05)
        term.wait(lambda _: "80% left" in self.line(term), bound=10)
        self.assertFalse([row for row in self.written(home, term, 0) if OWN.search(row)])
        self.assertIn("Claude I   empty until", self.line(term))

    def test_at_one_meter_a_line_a_still_line_is_at_rest_as_the_other_glides(self):
        home = self.home(80)
        term = self.opened(home, (26, 40))
        self.at(home, 1002)
        self.written(home, term, 30)
        self.at(home, 1002.35)
        self.written(home, term, 30, 100, "100% left")      # the reading that sizes the labels
        fresh = self.opened(self.home(30, 100), (26, 40))
        rest, = [line for line in fresh.screen().splitlines() if "30% left" in line]
        since = term.raw.stat().st_size
        self.at(home, 1002.72)                  # the first's glide over, the other's not
        self.assertEqual({row for row in self.after(term, "30% left", since) if "30% left" in row},
                         {rest})
        term.wait(lambda screen: 70 < int(re.findall(r"(\d+)% left", screen)[-1]) < 100, bound=10)

    def test_a_reading_a_short_screen_showed_at_once_stays_as_it_grows(self):
        home = self.home(20)
        term = self.opened(home)
        term.keys("Up", "Up")                   # onto Claude I's meter, which a short page keeps
        term.wait(lambda screen: any(line.strip() == "Claude I" for line in screen.splitlines()))
        term.resize(100, 7)                     # as tall as the terminal: nothing moves
        term.wait(lambda screen: "20% left" in screen and "Version " in screen
                  and "Fable" not in screen)
        self.at(home, 1002)
        self.written(home, term, 80)
        self.at(home, 1002 + GLIDE / 2)
        since = term.raw.stat().st_size
        term.resize(100, 40)
        self.after(term, "Subscriptions", since)
        self.assertEqual({found[2] for row in self.rows(term, since) if (found := OWN.search(row))},
                         {"80"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
