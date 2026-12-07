"""Under a tmux before 3.3 the menu over a seat paints the colour kept, as on 3.3.

The owner (24 Nov 2026), of ak in the whole window and opened inside a session: "the colors are
different here and there. This should not be ... they should take the color from the same code."
A tmux before 3.3 (`orch.FLOATS`) has no `display-popup -e`, so `Ctrl-b m` on a seat opened from
a terminal that answers no colour reads the colour kept as the key is pressed and hands it to the
menu in the plain popup, leaving tmux's and the session's environment untouched: kept from a
terminal whose own background is Nord's #2e3440, no cell of the popup is on #000000 or #08305d,
and its highlighted row is on the background the whole window's highlight takes there; where
nothing is kept, or the look does not read on it, the popup paints in its theme.  Black-box on
`AK_BIN` through tests/fixtures/akterm.py, tmux answering `tmux 3.2a` to `-V`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import settled
from fixtures.akterm import SERVER, Terminal, forget
from test_key_an_older_tmux_hands_the_menu_its_clients_colours import OlderTmux
from test_key_ctrl_b_m_hands_the_menu_its_terminals_colour import (
    BLACK, GREY, LIGHT, WHITE, drawn, part, sgr,
)

NORD = "2e3440"


def inside(rows):
    """The menu's cells inside a plain popup's box border."""
    return [row[1:-1] for row in rows[1:-1]]


def backgrounds(rows):
    """Every background colour (`48;...`) drawn on any cell of `rows`."""
    return {bg for row in rows for _, shown in row for bg in part(shown, "48")}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OlderTmuxKeptColour(OlderTmux, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Terminal(cls.home, "--help").exit_code()    # its tmux keeps a background only while up

    def on(self, style):
        done = self.home.tmux("set-option", "-g", "window-style", style, server=SERVER)
        self.assertEqual(done.code, 0, done.err)

    def seat(self, **env):
        self.on("default")      # a terminal that answers no colour: its seat's client holds none
        return super().seat(**env)

    def menu(self, background):
        """What a whole-window menu on `background`, which it keeps, draws in; then close it."""
        self.on(f"bg=#{background}")
        term = self.open(COLORTERM="truecolor")
        shown = drawn(settled(term, "esc leave", bound=60))
        self.home.tmux("kill-session", "-t", term.pane, server=SERVER)
        return shown

    def test_kept_colour_paints_the_popup_in_its_look(self):
        nord = self.menu(NORD)
        self.assertEqual(nord["plain"], {frozenset()})
        seat = self.seat(COLORTERM="truecolor")
        before = {scope: self.home.tmux("show-environment", *scope).out
                  for scope in (("-g",), ("-t", "=acme"))}
        cells = self.over(seat)
        self.assertFalse(backgrounds(cells) & {sgr(BLACK[0], "48"), sgr(BLACK[1], "48")})
        over = drawn(inside(cells))
        self.assertEqual(over["band"], nord["band"])
        self.assertEqual(over["plain"], {frozenset({sgr(NORD, "48")})})
        self.assertEqual(over["rule"], nord["rule"])
        after = {scope: self.home.tmux("show-environment", *scope).out
                 for scope in (("-g",), ("-t", "=acme"))}
        self.assertEqual(after, before)

        # read as the key is pressed: a new colour kept since reaches the next popup
        light = self.menu(LIGHT)
        self.assertNotEqual(light["band"], nord["band"])
        over = drawn(inside(self.over(seat)))
        self.assertEqual(over["band"], light["band"])
        self.assertEqual(over["plain"], {frozenset({sgr(LIGHT, "48")})})
        self.assertEqual(over["rule"], light["rule"])

    def test_nothing_kept_or_unreadable_colour_paints_in_its_theme(self):
        seat = self.seat(COLORTERM="truecolor")
        for kept, theme in ((None, BLACK), (GREY, WHITE)):
            with self.subTest(kept=kept):
                if kept is None:
                    forget(self.home)
                else:
                    self.menu(kept)
                over = drawn(inside(self.over(seat)))
                self.assertEqual(over, {
                    "plain": {frozenset({sgr(theme[0], "48")})},
                    "band": {frozenset({sgr(theme[1], "48")})},
                    "rule": frozenset({sgr(theme[2])}),
                })


if __name__ == "__main__":
    unittest.main()
