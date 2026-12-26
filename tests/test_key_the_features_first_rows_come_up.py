"""The features screen opened while its project's first `list` is still asked has the rows that
`list` brings come up where they land, as a page's rows come up, under its header and rule as they
stand.  The owner, 24 Nov 2026: a new row comes up, on every list.

Black-box: `AK_BIN` in a true-colour terminal on the held `AK_MOTION_CLOCK`, over
tests/test_key_a_list_whose_rows_came_or_went_comes_up.py's features home and command, judged as
that key judges, at rest as the screen opened again on those rows draws them; the command's
`features.json` is a pipe its first `list` reads until the test writes the rows into it.
"""

import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
from fixtures.akterm import SERVER, Terminal
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
import test_key_features_screen as features_screen

NAMES = [row["name"] for row in features_screen.ROWS]
TITLE = "agentkit · ACME"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheFeaturesFirstRowsComeUp(list_comes_up.ComesUp, unittest.TestCase):
    leave = list_comes_up.FeaturesListComesUp.leave

    @classmethod
    def setUpClass(cls):
        list_comes_up.FeaturesListComesUp.setUpClass.__func__(cls)

    def setUp(self):
        features_screen.FeaturesScreen.setUp(self)
        self.listed = self.home.path / "acme-features" / "features.json"
        self.listed.unlink()
        os.mkfifo(self.listed)
        # open both ways, so a `list` waits on its read of the pipe and never on opening it
        self.held = os.open(self.listed, os.O_RDWR)
        self.addCleanup(self.release)
        self.at(1000.0)
        self.term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.home.root / "clock")})
        self.addCleanup(self.home.tmux, "kill-session", "-t", self.term.pane, server=SERVER)

    def release(self):
        """The held `list` answers the rows, and every `list` after it reads them from a file."""
        if self.held is None:
            return
        rows = json.dumps(features_screen.ROWS)
        # swapped in whole, so a `list` opening the path finds the pipe or the file, never none
        swapped = self.listed.with_name("rows.json")
        swapped.write_text(rows)
        swapped.replace(self.listed)
        os.write(self.held, rows.encode())
        os.close(self.held)
        self.held = None

    def test_the_rows_the_first_list_brings_come_up_where_they_land(self):
        features_screen.steady(self.term, "›  1   acme-fix")
        self.term.keys("k")
        features_screen.steady(self.term, "ACME ›")
        self.term.keys("Enter")
        self.term.wait("asking for its features")
        self.at(self.now + 1)               # past FADE, short of TICK: the screen up, still asking
        settled(self.term, "asking for its features")

        self.release()
        first = settled(self.term, lambda screen: all(name in screen for name in NAMES))
        # half way at FADE/2 from the draw that has them, at rest just past FADE
        past = self.comes_up(first, *NAMES, rest=machines.FADE / 2 + 0.01)
        title = len(TITLE)
        self.assertEqual(plain(first[0][:title]), TITLE)
        self.assertEqual(first[0][:title], past[0][:title])     # the header and rule as they stand
        self.assertEqual(first[1], past[1])

        # at rest: as the screen opened again on the rows already read draws them
        self.term.keys("Escape")
        features_screen.steady(self.term, lambda screen: "esc leave" in screen
                               and "ACME ›" in screen)
        self.term.keys("Enter")
        self.term.wait("esc back")
        self.at(self.now + 1)               # past the page's FADE, short of TICK
        again = settled(self.term, lambda screen: all(name in screen for name in NAMES))
        rows = [machines.row_of(past, name) for name in NAMES]
        self.assertEqual([again[row] for row in rows], [past[row] for row in rows])
        self.leave(self.term, "3 hidden features")


if __name__ == "__main__":
    unittest.main(verbosity=2)
