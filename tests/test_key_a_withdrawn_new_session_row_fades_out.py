"""The new session's row fades out on the ak screen when Esc withdraws it: `n`, its row at rest,
then Esc: part way through `motion.LEAVES` the row's lines stand in their characters, each in a
colour between its own and the background, every other row as it was; past it, the screen as it
was before `n`, a seat's line ↓ opened open again.  A key sent during the fade is let go, and a
`not assigned yet` heading added for the row alone fades out with it.

The owner, 24 Nov 2026: "a removed row fades out and a new one comes up", the sessions list
first.  Black-box: the program `AK_BIN` names, in a true-colour terminal (tests/fixtures/akterm.py)
on the held motion clock (tests/fixtures/clock.py), over tests/test_key_menu_new_seat.py's home.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import clock
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akscreen import seat_line, words
from test_key_a_seat_gone_fades_out_on_the_ak_screen import (CSI, LEAVES, OPENED, UPDATE,
                                                              AkScreen, between, rgb)
from test_key_menu_new_seat import BORN, ROW_KEYS, seat_home

REST = OPENED + 1.0             # past motion.FADE, where the new session's row is at rest


def leaving(line, was, background):
    """Whether `line` shows what `was` did, each non-blank cell's ink and each highlighted cell's
    background between its own colour and the screen's `background`."""
    return plain(line) == plain(was) and all(
        (char == " " or between(rgb(now), rgb(then), background))
        and (rgb(then, 48) == background or between(rgb(now, 48), rgb(then, 48), background))
        for (char, now), (_, then) in zip(line, was))


def same_screen(rows, before):
    """Whether `rows` matches `before` cell for cell, the header's wall-clock minute aside."""
    return rows[1:] == before[1:] and rows[0][:-5] == before[0][:-5]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AWithdrawnNewSessionRowFadesOut(AkScreen, unittest.TestCase):
    def setUp(self):
        self.home, _ = seat_home(self)
        clock.standing(self.home, "AK_MOTION_CLOCK", OPENED)

    def begun(self):
        """Whether the fade has written its first frame: the born row as it stood, none of acme's."""
        return any("build and review:" in update and "acme" not in update for update in (
            CSI.sub("", update) for update in UPDATE.findall(
                self.raw.read_bytes().decode("utf-8", "replace"))))

    def born(self, term, before, moment):
        """`n` on ak's screen showing `before`, and its row at rest at `moment`, so no update of
        its coming up is told for the fade's first frame (`begun`): (n's screen, its looks then)."""
        mark = next(line[0][1] for line in before if plain(line).startswith("›"))
        term.keys("n")
        drawn = term.wait(ROW_KEYS)
        self.at(moment)

        def rested(rows):
            at = next((n for n, line in enumerate(rows)
                       if BORN.fullmatch(words(plain(line).rstrip()))), None)
            return (at is not None and rows[at][0][1] == mark
                    and "build and review:" in seat_line(list(map(plain, rows))))
        return drawn, self.shows(term, rested)

    def open_born(self):
        """ak's screen before `n`, then `n` and its row at rest: (term, before, at_rest, going)."""
        term, before = self.open()
        _, at_rest = self.born(term, before, REST)
        born = next(n for n, line in enumerate(at_rest)
                    if BORN.fullmatch(words(plain(line).rstrip())))
        crew = next(n for n, line in enumerate(at_rest) if "build and review:" in plain(line))
        return term, before, at_rest, (born, crew)

    def withdraw(self, term, clicked=None):
        """Esc on the born row, or with its screen `clicked` a click on its `esc back`, piped,
        waiting until the fade's first frame is out."""
        self.pipe(term)
        if clicked is None:
            term.keys("Escape")
        else:
            row, line = next((row, line) for row, line in enumerate(clicked.splitlines(), 1)
                             if "esc back" in line)
            at = f"{line.index('esc back') + 1};{row}"
            term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")
        term.wait(lambda screen: self.begun() or "esc leave" in screen)
        self.assertTrue(self.begun(), "Esc withdrew the row at once without fading it out")

    def test_esc_fades_the_row_out_and_returns_the_screen_as_before_n(self):
        term, before, at_rest, going = self.open_born()
        background = rgb(at_rest[0][0][1], 48)
        self.withdraw(term)
        self.at(REST + LEAVES / 2)
        self.shows(term, lambda rows: all(leaving(rows[n], at_rest[n], background) for n in going)
                   and all(rows[n] == at_rest[n] for n in range(len(rows)) if n not in going))
        self.at(REST + LEAVES + 0.05)
        self.shows(term, lambda rows: same_screen(rows, before))

    def test_a_key_sent_during_the_fade_is_let_go(self):
        term, before, at_rest, going = self.open_born()
        background = rgb(at_rest[0][0][1], 48)
        self.withdraw(term)
        self.at(REST + LEAVES / 2)
        mid = self.shows(term, lambda rows: all(
            leaving(rows[n], at_rest[n], background) for n in going))
        term.keys("Escape")         # would leave the menu if kept past the fade
        self.at(REST + LEAVES * 3 / 4)
        self.shows(term, lambda rows: all(
            leaving(rows[n], at_rest[n], background) and rows[n] != mid[n] for n in going))
        self.at(REST + LEAVES + 0.05)
        self.shows(term, lambda rows: same_screen(rows, before))
        term.keys("n")              # read after the Escape, had it been kept
        term.wait(ROW_KEYS)

    def line_kept(self, click):
        """A line ↓ opened before `n` is open again once Esc, or with `click` a click on `esc
        back`, has the row gone."""
        term, _ = self.open()
        term.keys("Down")           # acme highlighted, its line coming up
        self.at(REST)
        before = self.shows(term, lambda rows: any(plain(line).startswith("›  1   acme")
                                                  for line in rows)
                            and "build and review:" in seat_line(list(map(plain, rows))))
        born, _ = self.born(term, before, REST + 1.0)
        self.withdraw(term, born if click else None)
        self.at(REST + 1.0 + LEAVES + 0.05)
        self.shows(term, lambda rows: same_screen(rows, before))

    def test_a_line_opened_before_n_is_open_again_once_esc_has_the_row_gone(self):
        self.line_kept(click=False)

    def test_a_line_opened_before_n_is_open_again_once_a_click_on_esc_back_has_the_row_gone(self):
        self.line_kept(click=True)

    def test_not_assigned_yet_fades_with_the_row_when_it_is_the_only_unfiled_seat(self):
        done = self.home.run("git", "init", "-q", str(self.home.path / "code/acme"))
        self.assertEqual(done.code, 0, done.err)
        done = self.home.ak("orch", "project", "acme", "acme")
        self.assertEqual(done.code, 0, done.err)
        term, before, at_rest, born_rows = self.open_born()
        heading = next(n for n, line in enumerate(at_rest)
                       if plain(line).rstrip() == "not assigned yet")
        going = (heading, *born_rows)
        background = rgb(at_rest[0][0][1], 48)
        self.withdraw(term)
        self.at(REST + LEAVES / 2)
        self.shows(term, lambda rows: all(leaving(rows[n], at_rest[n], background) for n in going)
                   and all(rows[n] == at_rest[n] for n in range(len(rows)) if n not in going))
        self.at(REST + LEAVES + 0.05)
        self.shows(term, lambda rows: same_screen(rows, before))


if __name__ == "__main__":
    unittest.main(verbosity=2)
