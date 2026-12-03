"""A press on `r your runs`' effort or on Machines' home that changed something blinks its row
while the clock stands (the owner, 28 Nov 2026: "Build it per screen"): → on the reviewer in use
at medium of a model taking low, medium and high, every cell of that row on the accent, then
past motion.FADE that row at high on none.  A step that changes nothing blinks nothing, no cell
on the accent at any held moment: ← on that row once at low, its lowest, and ← on the row of
crux's history at medium, onto the low already held.  On the page of a stand-in whose record
takes over, Enter on `make this the home` blinks the row, config.toml then naming it `home`, and
Enter on `becoming the home` blinks it again and takes `home` out.
Black-box (tests/fixtures/akterm.py): each screen whole from tmux, the clock in AK_MOTION_CLOCK,
over the homes of tests/test_key_your_runs_effort_steps.py and
tests/test_key_the_home_is_picked_on_the_machines_page.py, a blink judged as
tests/test_key_a_press_on_your_runs_blinks_what_it_changed.py judges one."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_press_on_your_runs_blinks_what_it_changed as runs_blink
from test_key_a_press_on_your_runs_blinks_what_it_changed import RUNS, banded
import test_key_the_home_is_picked_on_the_machines_page as home_picked
from test_key_the_home_is_picked_on_the_machines_page import LATER, PICK, PICKED, machine_page
from test_key_your_runs_effort_steps import CRUX_HIGH, stepped
from test_key_your_runs_highlight import COLOURED


def reviewer(effort):
    """The keys from the start screen onto crux's reviewer row at `effort`."""
    return (*RUNS, ("Down", banded("Bolt 3")), ("Down", banded(f"Crux 2[ {effort}")))


def lit(rows, accent):
    """Whether a cell of `rows` is on `accent`."""
    return any(accent in look for row in rows for _, look in row)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnEffortSteppedBlinksItsRow(unittest.TestCase):
    opened = runs_blink.APressOnYourRunsBlinksWhatItChanged.opened
    terminal = runs_blink.APressOnYourRunsBlinksWhatItChanged.terminal
    at = runs_blink.APressOnYourRunsBlinksWhatItChanged.at
    shows = runs_blink.APressOnYourRunsBlinksWhatItChanged.shows
    settled = runs_blink.APressOnYourRunsBlinksWhatItChanged.settled
    blinks = runs_blink.APressOnYourRunsBlinksWhatItChanged.blinks
    past = runs_blink.APressOnYourRunsBlinksWhatItChanged.past

    def setUp(self):
        self.home = stepped()
        self.addCleanup(self.home.close)

    def test_right_to_a_higher_effort_blinks_the_row_then_shows_it(self):
        before = self.opened(self.home, *reviewer("medium"))
        crux = next(n for n, row in enumerate(before) if "Crux 2[ medium" in plain(row))
        self.term.keys("Right")
        self.blinks(before, crux, range(100))
        self.keys = reviewer("high")
        after = self.past(crux)
        self.assertTrue(plain(after[crux]).startswith(CRUX_HIGH), plain(after[crux]))
        self.assertFalse(lit(after, self.accent))

    def unlit(self, key):
        """`key` pressed: the clock held, a blink would stand until the next key, so none at any
        look."""
        self.term.keys(key)
        for _ in range(40):
            self.assertFalse(lit(self.shows(lambda rows: True), self.accent))

    def test_a_step_that_changes_nothing_blinks_nothing(self):
        self.opened(self.home, *reviewer("medium"))
        self.term.keys("Left")
        self.shows(lambda rows: self.at(self.now + 1) or banded("■ Crux 2[ low")(rows)
                   and not lit(rows, self.accent))
        self.settled()
        self.unlit("Left")          # low is its lowest
        self.term.keys("Down")
        self.shows(banded("□ Crux 2[ medium"))
        self.unlit("Left")          # onto low, held already: it lands on that row
        self.assertTrue(banded("■ Crux 2[ low")(self.settled()))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomePickedBlinksItsRow(unittest.TestCase):
    setUp = home_picked.TheHomeIsPickedOnTheMachinesPage.setUp
    told = home_picked.TheHomeIsPickedOnTheMachinesPage.told
    home_lines = home_picked.TheHomeIsPickedOnTheMachinesPage.home_lines
    at = runs_blink.APressOnYourRunsBlinksWhatItChanged.at
    shows = runs_blink.APressOnYourRunsBlinksWhatItChanged.shows
    settled = runs_blink.APressOnYourRunsBlinksWhatItChanged.settled
    blinks = runs_blink.APressOnYourRunsBlinksWhatItChanged.blinks
    past = runs_blink.APressOnYourRunsBlinksWhatItChanged.past
    page = None         # at rest the header names `c`'s page (settled)

    def terminal(self):
        """The stand-in's page, its row alone, in a terminal of its own, on the held clock."""
        term = Terminal(self.home, "attach", "--overlay", size=(100, 30), env={
            **COLOURED, "AK_NOW": LATER, "AK_MOTION_CLOCK": str(self.clock)})
        machine_page(term, 3, held=True)
        term.wait(lambda screen: "+ add a machine" not in screen and "the home" in screen)
        return term

    def test_enter_on_the_home_row_blinks_it_each_way(self):
        self.told("acme-mini", "back")
        self.clock = self.home.root / "clock"
        self.at(1000)
        self.term = self.terminal()
        pick = self.settled()
        row = next(n for n, line in enumerate(pick) if plain(line).startswith("›"))
        self.assertEqual(" ".join(plain(pick[row]).strip("› ").split()), PICK)
        # the accent, the `›`'s
        self.accent = next("48" + part[2:] for part in pick[row][0][1] if part.startswith("38;"))
        self.term.keys("Enter")
        self.blinks(pick, row, range(100))
        picked = self.past(row)
        self.assertEqual(" ".join(plain(picked[row]).strip("› ").split()), PICKED)
        self.assertEqual(self.home_lines(), [('home = "acme-mini"', True)])
        self.term.keys("Enter")
        self.blinks(picked, row, range(100))
        self.assertEqual(self.past(row), pick)
        self.assertEqual(self.home_lines(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
