"""A seat that arrives alone between two draws comes up on the ak screen: `theta`, started from
outside the menu between `acme` and `beta`, part way through `motion.FADE` from the read that
finds it stands on its row in its characters, each in a colour between the background and its
own, every other row as it was; past it the screen is the one `ak` opened afresh on that home
shows.  Started in the refresh a fourth seat begins in, both are there at once.

The owner (28 Nov 2026): "the row fades only when nothing else in the list changes at that
moment, otherwise it goes at once."  Black-box, on the home, seats and clock
tests/test_key_a_seat_gone_fades_out_on_the_ak_screen.py judges a seat gone on: with the clock
held, a row that comes up stays at its start, so a screen at rest there was drawn at rest.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, settled
from test_key_a_seat_gone_fades_out_on_the_ak_screen import OPENED, AkScreen, fading, row

FADE = 0.15                     # motion.FADE


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASeatArrivingAloneComesUp(AkScreen, unittest.TestCase):
    def test_theta_comes_up_where_it_lands_and_then_the_screen_is_the_one_ak_opens(self):
        term, _ = self.open()
        self.seat("theta")
        self.shows(term, lambda rows: row(rows, "theta") is not None)
        fresh, _ = self.open()

        def coming(rows):
            rest = looks(fresh.screen(colours=True))
            theta = row(rest, "theta")
            return fading(rows[theta], rest[theta]) and all(
                line == rest[n] for n, line in enumerate(rows) if n != theta)
        self.at(OPENED + FADE / 2)
        self.shows(term, coming)
        self.at(OPENED + FADE + 0.05)
        self.shows(term, lambda rows: rows == looks(fresh.screen(colours=True)))

    def test_theta_started_as_a_fourth_seat_begins_comes_at_once(self):
        term = self.in_one_read(lambda: (self.seat("theta"), self.seat("delta")))
        shown = settled(term, lambda text: "theta" in text and "delta" in text)
        _, rest = self.open()
        self.assertEqual(shown, rest)


if __name__ == "__main__":
    unittest.main(verbosity=2)
