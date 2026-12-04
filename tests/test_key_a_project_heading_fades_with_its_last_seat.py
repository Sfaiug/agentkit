"""A project's heading fades out with its last seat on the ak screen: `theta`, filed alone under
`atoll`, stopped from outside the menu while `acme` and `beta` stay filed under `acme`, part way
through `motion.LEAVES` atoll's heading and theta's row stand in the characters they had, each
in a colour between its own and the background, acme's rows as they were; past it the screen is
the one `ak` opened afresh on that home shows.  Stopped in the read that moves `beta` from
`zulu`, its only seat, to `atoll`, theta's row fades while both headings stand.

Black-box, on the home, seats, clock and helpers
tests/test_key_a_seat_gone_fades_out_on_the_ak_screen.py judges a seat gone on.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain
from test_key_a_seat_gone_fades_out_on_the_ak_screen import (LEAVES, OPENED, AkScreen, fading,
                                                              row)


def heading(rows, project):
    """The screen row, from 0, `project`'s heading is on."""
    return next(n for n, line in enumerate(rows) if plain(line) == project)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AProjectsHeadingFadesWithItsLastSeat(AkScreen, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.seat("theta")
        for project in ("acme", "atoll", "zulu"):
            done = self.home.run("git", "init", "-q", str(self.home.path / "code" / project))
            self.assertEqual(done.code, 0, done.err)
        for name, project in (("acme", "acme"), ("theta", "atoll"), ("beta", "acme")):
            self.file(name, project)

    def file(self, name, project):
        """`name` filed under `project` from outside the menu."""
        done = self.home.ak("orch", "project", name, project)
        self.assertEqual(done.code, 0, done.err)

    def test_atoll_fades_with_theta_and_then_the_screen_is_the_one_ak_opens(self):
        term, before = self.open()
        going = [heading(before, "atoll"), row(before, "theta")]
        kept = [heading(before, "acme"), row(before, "acme"), row(before, "beta")]
        self.pipe(term)
        self.stop("theta")
        term.wait(lambda _: self.begun())
        self.at(OPENED + LEAVES / 2)
        self.shows(term, lambda rows: all(fading(rows[n], before[n]) for n in going)
                   and all(rows[n] == before[n] for n in kept))
        self.at(OPENED + LEAVES + 0.05)
        fresh, _ = self.open()
        self.shows(term, lambda rows: rows == looks(fresh.screen(colours=True)))

    def test_the_headings_stand_as_theta_goes_while_beta_moves_from_zulu_to_atoll(self):
        self.file("beta", "zulu")
        _, before = self.open()
        theta = row(before, "theta")
        headings = [heading(before, project) for project in ("atoll", "zulu")]
        term = self.in_one_read(lambda: (self.file("beta", "atoll"), self.stop("theta")))
        term.wait(lambda _: self.begun())
        self.at(OPENED + LEAVES / 2)
        self.shows(term, lambda rows: fading(rows[theta], before[theta])
                   and all(rows[n] == before[n] for n in headings))


if __name__ == "__main__":
    unittest.main(verbosity=2)
