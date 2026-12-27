"""A field typed and saved with Enter on a `c` page blinks where it stands where the save changed
its setting (the owner, 28 Nov 2026: "Build it per screen"; "A press that changes nothing blinks
nothing"): a subscription's price, its cell alone, once the page is drawn again with the value
saved, while the clock stands; past motion.FADE, the page as opened afresh with the new value.
Black-box: `AK_BIN` in tmux (tests/fixtures/akterm.py), the clock in AK_MOTION_CLOCK, reusing
tests/test_key_a_press_that_changes_a_value_flashes.py's helpers."""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_press_that_changes_a_value_flashes as value_flashes
from test_key_one_highlight import SELECTION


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
        self.fakes["claude"].answer("usage", json.dumps({"error": None, "meters": [
            {"name": "weekly", "used": 16, "window_secs": 604800}]}))
        self.home.write(".agentkit/state/logins.json", {"anthropic": {"default": {
            "email": None, "ends": None, "plan": "max 20x", "checked_at": time.time()}}})
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.open("Subscriptions")
        term.wait("a month")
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

    def test_a_subscriptions_price_saved_blinks_its_cell(self):
        self.opened("config_subscriptions")
        self.shows(lambda rows: self.at(self.now + 1) or "84%" in plain(rows[3]))    # its meter up
        first, row = self.settled(), 3
        cell = [at for at, (_, look) in enumerate(first[row]) if SELECTION in look]
        for typed, saved in (("BSpace", "5"), "205"), (["BSpace"] * 3, "200"):   # emptied: the list
            self.term.keys("Enter", *typed, "Enter")
            self.shows(lambda rows: plain(rows[row])[cell[0]:cell[-1] + 1].strip() == saved
                       and "⏎ change the price" in "".join(map(plain, rows)))
            rest = self.afresh(lambda term: None)
            self.blinks(rest, row, cell)
            self.past(row)
            self.term.keys("Enter")
            self.term.wait("⏎ save")
            self.term.keys("Enter")                             # as it was
            self.unlit(rest, row)


if __name__ == "__main__":
    unittest.main(verbosity=2)
