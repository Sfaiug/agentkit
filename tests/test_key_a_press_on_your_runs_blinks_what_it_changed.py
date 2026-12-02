"""A press on `r your runs` that changed what it shows blinks where it landed while the clock
stands: Space on a builder's row not in use, every cell of that row, and `p`, → onto a model that
is on, Space, that model's cell, on the accent, their characters and all else as before.  Past
motion.FADE and what moves after, the page matches one opened afresh at rest, the builder in use
and the model off (the owner, 28 Nov 2026); presses that change nothing are held in
tests/test_a_press_that_changes_nothing_blinks_nothing.py.
Black-box (tests/fixtures/akterm.py): each screen whole from tmux, the clock in AK_MOTION_CLOCK,
over the history of tests/test_key_your_runs_screen.py and the boards of
tests/test_key_models_company_list.py."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
from test_key_a_press_on_the_model_grid_blinks_its_cell import cell_text, lit
import test_key_a_press_that_changes_a_value_flashes as value_flashes
from test_key_models_company_list import Opened
from test_key_models_on import MODELS as LISTED
from test_key_models_own_tables import MODELS, TEAMS, home_of
from test_key_your_runs_highlight import COLOURED

RUNS = (("c", "r your runs"), ("r", "p models"))       # `r your runs` from the start screen


def banded(text):
    """A test of a screen: the row showing `text` is on another background than the rule's."""
    back = lambda cell: {part for part in cell[1] if part.startswith("48;")}
    return lambda rows: any(back(row[-1]) != back(rows[1][-1])
                            for row in rows if text in plain(row))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressOnYourRunsBlinksWhatItChanged(Opened):
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past

    def opened(self, home, *keys):
        """The screen at rest over `home` on the held clock, `keys` -- each a key and what shows
        it taken, its text or a test of the screen -- pressed from the start screen; the accent
        a mark that is on is drawn in."""
        self.home, self.keys, self.page, self.clock = home, keys, None, home.root / "clock"
        self.at(1000)
        self.term = self.terminal()
        rest = self.settled()
        on = next(look for row in rest for char, look in row if char == "■")
        self.accent = next("48" + part[2:] for part in on if part.startswith("38;"))
        return rest

    def terminal(self):
        """`self.keys` taken in a terminal of its own, each seen before the clock moves: a move
        read once it has would start there and never end."""
        term = Terminal(self.home, size=(100, 30), env={
            **COLOURED, "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc leave")
        for key, taken in self.keys:
            term.keys(key)
            term.wait(taken) if isinstance(taken, str) else self.shows(taken, term)
        return term

    def test_space_on_a_builder_not_in_use_blinks_its_row(self):
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        akconfig.write(home, MODELS, orchestrator="nova", workers=[], reviewers=["crux"])
        before = self.opened(home, *RUNS, ("Down", banded("Bolt 3")))
        bolt = next(n for n, row in enumerate(before) if plain(row).startswith("□ Bolt 3"))
        self.term.keys("Space")
        self.blinks(before, bolt, range(100))
        # in use, the team counts the orchestrator's row of no effort recorded over it
        self.keys = (*RUNS, ("Down", banded("○ Acme Nova")), ("Down", banded("Bolt 3")))
        self.assertTrue(banded("■ Bolt 3")(self.past(bolt)))

    def test_space_on_a_model_on_in_the_company_list_blinks_its_cell(self):
        akconfig.write(self.home, {name: LISTED[name] for name in ("mid", "bolt", "flash")},
                       orchestrator="mid", workers=["flash"])
        before = self.opened(self.home, *RUNS, ("p", "Acme Max 5"), (
            "Right", lambda rows: any("Acme Max 5" in cell_text(row) for row in rows)))
        acme = next(n for n, row in enumerate(before) if "Acme Max 5" in plain(row))
        model = lit(before[acme])
        self.assertEqual(cell_text(before[acme]).strip(), "■ Acme Max 5")
        self.term.keys("Space")
        self.blinks(before, acme, model)
        after = self.past(acme)
        self.assertEqual(cell_text(after[acme]).strip(), "□ Acme Max 5")


if __name__ == "__main__":
    unittest.main(verbosity=2)
