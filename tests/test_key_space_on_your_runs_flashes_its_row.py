"""Space on a row of `config · your runs` whose mark it flips (a builder's or reviewer's marked or
unmarked, an orchestrator's row taking the one orchestrator mark), or a click on that mark,
flashes that row as drawn on the accent for motion.FADE, every line of it as wide as drawn
(layout_width, and every folded line on 40 cells), its characters and all else as before, before
the page counts for the team so marked; past the flash the page is as it is after that press.
Space on the orchestrator drawn in use changes nothing and flashes nothing (pinned in-process in
tests/test_a_press_that_changes_nothing_blinks_nothing.py too).  config.toml stays byte for byte
as it was throughout.

Black-box (tests/fixtures/akterm.py): `AK_BIN` in a terminal in every colour on a held
AK_MOTION_CLOCK over tests/test_key_your_runs_screen.py's history, judged with `blinks` and
`past` of tests/test_key_a_press_that_changes_a_value_flashes.py; fails against /bin/false."""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import SERVER, Terminal
import test_key_a_press_that_changes_a_value_flashes as value_flashes
from test_key_models_own_tables import NOVA, home_of
from test_key_one_highlight import click
from test_key_your_runs_highlight import COLOURED
from test_key_your_runs_screen import AT_100, AT_40, TEAMS

RUNS = ((("c",), "Your runs"),     # `Your runs` on `c`, once its first line and keys are drawn
        ((*["Down"] * 20, "Enter"), lambda screen: "Your team now" in screen and "esc back" in screen))


def banded(text):
    """A test of a screen: the row showing `text` is on another background than the rule's."""
    back = lambda cell: {part for part in cell[1] if part.startswith("48;")}
    return lambda rows: any(back(row[0]) != back(rows[1][0])
                            for row in rows if text in plain(row))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SpaceOnYourRunsFlashesItsRow(unittest.TestCase):
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past

    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.written = self.config.read_bytes()

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)

    def settled(self, term=None):
        """The screen at rest, the clock 10 s on: `your runs` in the header (at any width, 40
        included where `config · ` is shed), and the same again."""
        self.at(self.now + 10)
        was = None
        while (rows := self.shows(lambda rows: "your runs" in plain(rows[0]), term)) != was:
            was = time.sleep(0.2) or rows
        return rows

    def opened(self, *keys, size=(100, 30)):
        """`config · your runs` at rest over `self.home` on the held clock at `size`, `keys` --
        each a key and what shows it taken, its text or a test of the screen -- pressed from the
        start screen; the accent a filled mark is drawn in."""
        self.keys, self.size, self.clock = keys, size, self.home.root / "clock"
        self.at(1000)
        self.term = self.terminal()
        rest = self.settled()
        on = next(look for row in rest for char, look in row if char == "■")
        self.accent = next("48" + part[2:] for part in on if part.startswith("38;"))
        return rest

    def terminal(self):
        """`self.keys` taken in a terminal of its own, each seen before the clock moves: a move
        read once it has would start there and never end."""
        term = Terminal(self.home, size=self.size, env={
            **COLOURED, "AK_MOTION_CLOCK": str(self.clock)})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        for keys, taken in RUNS:
            term.keys(*keys)
            term.wait(taken)
        for key, taken in self.keys:
            term.keys(key)
            term.wait(taken) if isinstance(taken, str) else self.shows(taken, term)
        return term

    def reach_space(self, expected):
        """For `past`: press Space on the fresh terminal, moving the clock till `expected` shows."""
        def reach(fresh):
            fresh.keys("Space")
            self.shows(lambda rows: self.at(self.now + 1) or any(
                expected in plain(row) for row in rows), fresh)
        return reach

    def row_of(self, screen, prefix):
        """The index of the line on `screen` whose plain text starts with `prefix`."""
        return next(n for n, row in enumerate(screen) if plain(row).startswith(prefix))

    def move(self, key, target):
        """Press `key` on `self.term`, wait till `target`'s row is banded, and settle."""
        self.term.keys(key)
        self.shows(lambda rows: self.at(self.now + 1) or banded(target)(rows))
        return self.settled()

    def blinks_rows(self, before, line_numbers, cells):
        """Wait for `cells` of each row in `line_numbers` on the accent, their characters and all
        else as `before`."""
        but = lambda rows: [[char if number in line_numbers and cell in cells else (char, look)
                             for cell, (char, look) in enumerate(line)]
                            for number, line in enumerate(rows)]
        self.shows(lambda rows: but(rows) == but(before) and all(
            self.accent in rows[n][cell][1] for n in line_numbers for cell in cells))

    def end_blink(self, row):
        """Move the clock past the blink on `row` and settle."""
        self.shows(lambda rows: self.at(self.now + 1) or all(
            self.accent not in look for _, look in rows[row]))
        return self.settled()

    def test_space_on_builders_and_reviewers_flashes_their_row(self):
        before = self.opened(("Down", banded(f"○ {NOVA}")), ("Down", banded("■ Bolt 3 max")))
        bolt = self.row_of(before, "■ Bolt 3 max")
        # marked builder -> unmarked: flashes before recounting to `Marked together`
        self.term.keys("Space")
        self.blinks(before, bolt, range(100))
        unmarked = self.past(bolt, self.reach_space("□ Bolt 3 max"))
        self.assertTrue(any("Marked together: 33 of 64 tasks went live" in plain(row)
                            for row in unmarked))
        bolt_after = self.row_of(unmarked, "□ Bolt 3 max")
        # unmarked builder -> marked again: flashes and restores `Your team now`
        self.term.keys("Space")
        self.blinks(unmarked, bolt_after, range(100))
        restored = self.past(bolt_after)
        self.assertEqual(restored, before)
        # unmarked builder no longer in config (gale): flashes and counts beside bolt
        before_gale = self.move("Down", "□ gale high")
        gale = self.row_of(before_gale, "□ gale high")
        self.keys = (*self.keys, ("Down", banded("□ gale high")))
        self.term.keys("Space")
        self.blinks(before_gale, gale, range(100))
        with_gale = self.past(gale, self.reach_space("■ gale high"))
        self.assertTrue(any("Marked together: 33 of 64 tasks went live" in plain(row)
                            for row in with_gale))
        # restore gale before moving to the reviewers so `past` compares cleanly
        self.term.keys("Space")
        self.blinks(with_gale, gale, range(100))
        self.end_blink(gale)
        # marked reviewer (crux) -> unmarked
        before_crux = self.move("Down", "■ Crux 2[ medium")
        crux = self.row_of(before_crux, "■ Crux 2[ medium")
        self.keys = (*self.keys, ("Down", banded("■ Crux 2[ medium")))
        self.term.keys("Space")
        self.blinks(before_crux, crux, range(100))
        after_crux = self.past(crux, self.reach_space("□ Crux 2[ medium"))
        crux_after = self.row_of(after_crux, "□ Crux 2[ medium")
        # restore crux, then mark unmarked reviewer (echo)
        self.term.keys("Space")
        self.blinks(after_crux, crux_after, range(100))
        self.end_blink(crux_after)
        before_echo = self.move("Down", "□ echo medium")
        echo = self.row_of(before_echo, "□ echo medium")
        self.keys = (*self.keys, ("Down", banded("□ echo medium")))
        self.term.keys("Space")
        self.blinks(before_echo, echo, range(100))
        after_echo = self.past(echo, self.reach_space("■ echo medium"))
        self.assertTrue(plain(after_echo[echo]).startswith("■ echo medium"))
        self.assertTrue(any("Marked together: 23 of 74 tasks went live" in plain(row)
                            for row in after_echo))

    def test_space_on_an_orchestrator_flashes_only_when_it_takes_the_mark(self):
        before = self.opened()
        # Space on the orchestrator drawn in use changes nothing (in-process no-blink check in
        # test_a_press_that_changes_nothing_blinks_nothing.py)
        self.term.keys("Space")
        # move down onto the unmarked orchestrator row: the first row is still marked
        before_low = self.move("Down", f"○ {NOVA} low")
        self.assertTrue(any(plain(row).startswith(f"● {NOVA} high") for row in before_low))
        self.assertTrue(any(AT_100[0] in plain(row) for row in before_low))
        low = self.row_of(before_low, f"○ {NOVA} low")
        self.keys = (("Down", banded(f"○ {NOVA}")),)
        self.term.keys("Space")
        self.blinks(before_low, low, range(100))
        after = self.past(low, self.reach_space(f"● {NOVA} low"))
        self.assertTrue(any("Marked together: 23 of 44 tasks went live" in plain(row)
                            for row in after))
        self.assertTrue(any(plain(row).startswith(f"○ {NOVA} high") for row in after))

    def test_click_on_a_mark_flashes_that_row(self):
        # highlight starts on the first orchestrator; click Bolt's mark directly
        before = self.opened()
        bolt = self.row_of(before, "■ Bolt 3 max")
        self.term.type(click(1, bolt + 1))
        self.blinks(before, bolt, range(100))
        self.keys = (("Down", banded(f"○ {NOVA}")), ("Down", banded("■ Bolt 3 max")))
        unmarked = self.past(bolt, self.reach_space("□ Bolt 3 max"))
        bolt_after = self.row_of(unmarked, "□ Bolt 3 max")
        self.assertTrue(banded("□ Bolt 3 max")(unmarked))
        # clicking Bolt's mark again flashes it and restores the opening page
        self.term.type(click(1, bolt_after + 1))
        self.blinks(unmarked, bolt_after, range(100))
        restored = self.past(bolt_after)
        self.assertTrue(plain(restored[bolt]).startswith("■ Bolt 3 max"))
        self.assertTrue(any(AT_100[0] in plain(row) for row in restored))

    def test_folded_row_flashes_every_line_and_wide_row_flashes_as_wide_as_drawn(self):
        # on 40 cells Bolt spans 4 folded lines: every line flashes across all 40 cells
        before = self.opened(("Down", banded(f"○ {NOVA}")), ("Down", banded("■ Bolt 3 max")),
                             size=(40, 50))
        bolt = self.row_of(before, "■ Bolt 3 max")
        self.assertEqual([plain(row).rstrip() for row in before[bolt:bolt + 4]], AT_40[15:19])
        self.term.keys("Space")
        self.blinks_rows(before, range(bolt, bolt + 4), range(40))
        after = self.past(bolt, self.reach_space("□ Bolt 3 max"))
        bolt_after = self.row_of(after, "□ Bolt 3 max")
        self.assertEqual([plain(row).rstrip() for row in after[bolt_after:bolt_after + 4]],
                         ["□ Bolt 3 max", *AT_40[16:19]])
        self.assertTrue(any("Marked together:" in plain(row) for row in after))
        self.assertTrue(any("33 of 64 tasks went live," in plain(row) for row in after))
        # on 130 cells layout_width is 120: only columns 1..120 flash, never 121..130
        wide = self.opened(("Down", banded(f"○ {NOVA}")), ("Down", banded("■ Bolt 3 max")),
                           size=(130, 30))
        bolt = self.row_of(wide, "■ Bolt 3 max")
        self.term.keys("Space")
        self.blinks(wide, bolt, range(120))
        after_wide = self.past(bolt, self.reach_space("□ Bolt 3 max"))
        self.assertTrue(any(plain(row).startswith("□ Bolt 3 max") for row in after_wide))


if __name__ == "__main__":
    unittest.main(verbosity=2)
