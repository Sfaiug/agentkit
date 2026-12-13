"""A seat that arrives alone between two draws comes up on the ak screen: `theta`, started from
outside the menu between `acme` and `beta`, part way through `motion.FADE` from the read that
finds it stands on its row in its characters, each in a colour between the background and its
own, every other row as it was; past it the screen is the one `ak` opened afresh on that home
shows.  Started in the refresh a fourth seat begins in, or another seat changes project in, the
list is at rest on the first draw that has it.

The owner (28 Nov 2026): "the row fades only when nothing else in the list changes at that
moment, otherwise it goes at once."  Black-box, on the home, seats, clock and helpers
tests/test_key_a_seat_gone_fades_out_on_the_ak_screen.py judges a seat gone on.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks
from fixtures.akterm import SERVER, Terminal
from test_key_a_seat_gone_fades_out_on_the_ak_screen import (CSI, OPENED, SIZE, UPDATE, AkScreen,
                                                              fading, row)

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

    def first(self, *need):
        """What the screen back wrote up to the end of the first update by which it has written
        each word in `need`, in one update or several, or None before then."""
        text, written = self.raw.read_bytes().decode("utf-8", "surrogateescape"), ""
        for update in UPDATE.finditer(text):
            written += CSI.sub("", update[1])
            if all(word in written for word in need):
                return text[:update.end()].encode("utf-8", "surrogateescape")
        return None

    def assert_first_at_rest(self, term, *need):
        """The terminal as the first update carrying every word in `need` left it matches a fresh
        open at rest (its header's clock aside)."""
        term.wait(lambda _: self.first(*need) is not None)
        # tmux may be read part way through an update, so the terminal as that first one left it
        # is written again on a terminal of its own, byte for byte, then titled, which no cell
        # shows: tmux has taken in every byte before
        kept = self.home.root / "first"
        kept.write_bytes(self.first(*need))
        again = Terminal(self.home, "-c", 'stty -opost; cat "$0"; printf "\033]2;kept\a"',
                         str(kept), program="sh", size=SIZE)
        again.wait(lambda _: self.home.tmux("display-message", "-p", "-t", again.pane,
                                            "#{pane_title}", server=SERVER).out.strip() == "kept")
        drawn = looks(again.screen(colours=True))
        _, rest = self.open()
        # the header's clock reads the minute each was drawn in
        self.assertEqual(drawn[1:], rest[1:])

    def test_theta_started_as_a_fourth_seat_begins_comes_at_once(self):
        term = self.in_one_read(lambda: (self.seat("theta"), self.seat("delta")))
        self.assert_first_at_rest(term, "theta", "delta")

    def test_theta_started_as_beta_changes_project_comes_at_once(self):
        self.repos("acme", "atoll")
        for name in ("acme", "beta"):
            self.file(name, "acme")
        term = self.in_one_read(lambda: (self.file("beta", "atoll"), self.seat("theta")))
        self.assert_first_at_rest(term, "theta", "atoll")


if __name__ == "__main__":
    unittest.main(verbosity=2)
