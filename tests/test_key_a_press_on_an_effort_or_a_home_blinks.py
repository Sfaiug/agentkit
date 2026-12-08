"""A press on Machines' home that changed something blinks its row while the clock stands (the
owner, 28 Nov 2026: "Build it per screen"): on the page of a stand-in whose record takes over,
Enter on `make this the home` blinks the row, config.toml then naming it `home`, and Enter on
`becoming the home` blinks it again and takes `home` out.
Black-box (tests/fixtures/akterm.py): each screen whole from tmux, the clock in AK_MOTION_CLOCK,
over the home of tests/test_key_the_home_is_picked_on_the_machines_page.py, a blink judged as
tests/test_key_a_press_that_changes_a_value_flashes.py judges one."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_press_that_changes_a_value_flashes as value_flashes
import test_key_the_home_is_picked_on_the_machines_page as home_picked
from test_key_the_home_is_picked_on_the_machines_page import LATER, PICK, PICKED, machine_page
from test_key_your_runs_highlight import COLOURED


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheHomePickedBlinksItsRow(unittest.TestCase):
    setUp = home_picked.TheHomeIsPickedOnTheMachinesPage.setUp
    told = home_picked.TheHomeIsPickedOnTheMachinesPage.told
    home_lines = home_picked.TheHomeIsPickedOnTheMachinesPage.home_lines
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past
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
