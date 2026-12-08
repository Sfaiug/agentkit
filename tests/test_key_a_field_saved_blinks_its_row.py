"""A field typed and saved with Enter on a `c` page blinks its row where the save changed its
setting (the owner, 28 Nov 2026: "Build it per screen"; "A press that changes nothing blinks
nothing"): Money's `VAT` and a machine's `runs at once`, each typed a new value and Enter, that
row on the accent over the columns a mark's blink covers (column 1 to the layout's last) once the
page is drawn again with the value saved, while the clock stands; past motion.FADE, the page as
opened afresh with the new value.  Typing the same value again, and Esc, blink nothing.
Black-box: `AK_BIN` in tmux (tests/fixtures/akterm.py), the clock in AK_MOTION_CLOCK, reusing
tests/test_key_a_press_that_changes_a_value_flashes.py's helpers."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_press_that_changes_a_value_flashes as value_flashes


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AFieldSavedBlinksItsRow(unittest.TestCase):
    opened = value_flashes.APressThatChangesAValueFlashes.opened
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past

    def terminal(self):
        """`self.page` opened through `AK_BIN`'s `c` screen on the held clock."""
        self.home.env.pop("AK_MAX_RUNS", None)      # the suites' own, over the file under test
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc leave")
        term.keys("c")
        term.wait("› Fable 5.1")
        if self.page == "config_money":
            term.keys(*["Down"] * 10, "Up")
            term.wait("› Money")
            term.keys("Enter")
            term.wait("Currency")
        elif self.page == "config_machines":
            term.keys(*["Down"] * 5)
            term.wait("› Machines")
            term.keys("Enter")
            term.wait("+ add a machine")
            term.keys("Enter")
            term.wait("runs at once")
        else:
            raise AssertionError(f"unexpected page: {self.page!r}")
        return term

    def afresh(self, reach):
        """The page opened afresh at rest without moving `self.clock`, so any standing blink on
        `self.term` stays frozen while the expected screen is read."""
        clock, now = self.clock, self.now
        try:
            self.clock = self.home.root / "fresh-clock"
            self.at(1000)
            fresh = self.terminal()
            self.settled(fresh)
            reach(fresh)
            return self.settled(fresh)
        finally:
            self.clock, self.now = clock, now

    def unlit(self, expected, row):
        """With the clock standing, a blink would hold on `self.accent`: wait for the field to
        close back to `expected` and check nothing lights."""
        self.shows(lambda rows: rows == expected)
        for _ in range(40):
            rows = self.shows(lambda rows: True)
            self.assertFalse(any(self.accent in look for line in rows for _, look in line),
                             f"unexpected blink on row {row}:\n{self.term.screen()}")

    def save_and_check(self, row, typed, shown, reach):
        """Open the field on `row`, type `typed` and Enter: while the clock stands it blinks over
        the columns a mark's blink covers with the new value drawn, and past motion.FADE matches
        the page opened afresh."""
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        if typed:
            self.term.type(typed)
        self.term.keys("Enter")
        self.shows(lambda rows: shown in plain(rows[row])
                   and any("⏎ open" in plain(line) for line in rows))
        expected = self.afresh(reach)
        self.blinks(expected, row, range(100))
        after = self.past(row, reach=reach)
        self.assertIn(shown, plain(after[row]))
        return after

    def test_money_vat_saved_blinks_its_row(self):
        first = self.opened("config_money")
        vat = next(n for n, row in enumerate(first) if "VAT" in plain(row))

        def reach(term):
            term.keys("Down")
            term.wait("› VAT")

        reach(self.term)
        self.settled()
        after = self.save_and_check(vat, "19", "19% · added to list prices", reach)

        # typing the same value again blinks nothing
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        self.term.type("19")
        self.term.keys("Enter")
        self.unlit(after, vat)

        # Esc blinks nothing
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        self.term.type("25")
        self.term.keys("Escape")
        self.unlit(after, vat)

        # clearing a set VAT blinks its row too
        self.save_and_check(vat, "", "none", reach)

    def test_machine_runs_at_once_saved_blinks_its_row(self):
        first = self.opened("config_machines")
        runs = next(n for n, row in enumerate(first) if "runs at once" in plain(row))

        def reach(term):
            term.keys("Down", "Down")
            term.wait("› runs at once")

        reach(self.term)
        self.settled()
        after = self.save_and_check(runs, "4", "  4", reach)

        # typing the same value again blinks nothing
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        self.term.type("4")
        self.term.keys("Enter")
        self.unlit(after, runs)

        # Esc blinks nothing
        self.term.keys("Enter")
        self.term.wait("⏎ save")
        self.term.type("9")
        self.term.keys("Escape")
        self.unlit(after, runs)

        # clearing the cap with 0 blinks its row too
        self.save_and_check(runs, "0", "no limit", reach)


if __name__ == "__main__":
    unittest.main(verbosity=2)
