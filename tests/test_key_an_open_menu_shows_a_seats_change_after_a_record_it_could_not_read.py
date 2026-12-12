"""An open menu shows a seat's change after a record it could not read.

Every open screen's rows come from one thread, and a round of it that raised anything but the few
kinds its read was caught for ended it: that screen showed its last good read until it was
closed.  A seat's record whose `usage_wait` is no dict -- a hand edit, a torn disk, a later
format -- raised on every read.  The seat's record is written so, the screen given more than the
longest it goes between looks at its records to meet it, then written whole, and the seat's row
then shows its new word.  Black-box: the program `AK_BIN` names runs in a person's terminal
(tests/fixtures/akterm.py) beside a seat of tests/fixtures/akseat.py.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from test_key_an_open_menu_draws_a_word_a_seat_held_half_a_second import SPENT
from test_key_idle_screen_reads_only_what_changed import row

STIR = 1.0        # seconds: the longest an open screen goes between looks at its seats' records
OUT = {**SPENT, "word": "out of usage"}     # as ak records it: the word beside the wait it is from


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnOpenMenuShowsASeatsChangeAfterARecordItCouldNotRead(unittest.TestCase):
    def setUp(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])
        self.seat = Seat(home, "acme")
        self.menu = Terminal(home, size=(100, 24))
        self.menu.wait(row("acme", "○ idle"), bound=120)
        record = self.seat.state_file
        deadline = time.monotonic() + 120
        # the first look's word, written a moment after its record, would land over ours
        while not record.exists() or "word" not in json.loads(record.read_text()):
            self.assertLess(time.monotonic(), deadline, "the screen never looked at acme")
            time.sleep(0.05)

    def test_the_row_shows_the_record_once_it_is_whole_again(self):
        self.seat.replace_state({**OUT, "usage_wait": "x"})
        time.sleep(3 * STIR)                # met, which draws nothing
        self.seat.replace_state(OUT)
        self.menu.wait(row("acme", "out of usage"))


if __name__ == "__main__":
    unittest.main()
