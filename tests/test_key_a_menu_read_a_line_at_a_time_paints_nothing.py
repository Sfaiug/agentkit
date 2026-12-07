"""The menu read a line at a time draws as under NO_COLOR: no colour and no background.

The owner (20 Nov 2026): "the background of the terminal which the user has in its setting should
be used, and ak just sits on top of that."  With no keyboard the menu cannot ask the terminal its
colour, so no shade it picks is sure to read there, and it picks none.  Black-box: `AK_BIN` runs
in a person's terminal of 24-bit colour (tests/fixtures/akterm.py) whose own background, its
panes' `window-style`, is Nord's #2e3440, over a seat (tests/fixtures/akseat.py); the menu opened
from the keyboard there still draws its text in colour.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import AK, REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMenuReadALineAtATimePaintsNothing(unittest.TestCase):
    def test_from_a_pipe_no_colour_and_from_the_keyboard_colour(self):
        with Home() as home:
            Seat(home, "acme")
            # The terminals' tmux keeps the background a test sets only while it is up, and a
            # terminal left open keeps it up.
            Terminal(home, "--help").exit_code()
            done = home.tmux("set-option", "-g", "window-style", "bg=#2e3440", server=SERVER)
            self.assertEqual(done.code, 0, done.err)
            env = {"COLORTERM": "truecolor"}
            piped = Terminal(home, "-c", 'sleep 20 | "$0"', AK, program="sh", env=env)
            piped.wait(lambda text: "acme" in text and text.rstrip().endswith(">"), 60)
            shown = piped.screen(colours=True)
            self.assertNotIn("38;", shown)
            self.assertNotIn("48;", shown)
            keyed = Terminal(home, env=env)
            keyed.wait(lambda text: "acme" in text and "esc leave" in text, 60)
            self.assertIn("38;2;", keyed.screen(colours=True))


if __name__ == "__main__":
    unittest.main()
