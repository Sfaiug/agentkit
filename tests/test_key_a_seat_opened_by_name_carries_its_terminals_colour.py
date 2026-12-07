"""A seat opened by name from a terminal carries that terminal's colour, as one opened from ak's
screen does.

The owner (24 Nov 2026), of ak in the whole window and opened inside a session: "Have 100%
consistency, they should take the color from the same code."  `ak orch NAME` typed in a terminal
asks it what a menu asks at its start, and the tmux client it starts holds the answer: a terminal
on Nord's #2e3440 opens the seat by name, then one on #ffffff opens ak's screen; Ctrl-b m over
the seat on the first: no cell of the popup on #ffffff or the white theme's selection, its
highlighted row on the background the whole window's highlight takes on #2e3440.  What was typed
as ak started, before it asked, reaches the seat.  The same under a tmux answering `tmux 3.2a` to
`-V`.  Black-box on `AK_BIN`, the seat, terminals and helpers those of
tests/test_key_ctrl_b_m_takes_its_own_terminals_colour.py.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.aklooks import settled
import test_key_ctrl_b_m_takes_its_own_terminals_colour as own
from test_key_the_menu_over_a_seat_takes_its_terminals_answer import ground, grounds, highlight

TYPED = "typed-as-ak-started"


class ByName:
    def test_ctrl_b_m_paints_the_colour_of_the_terminal_the_seat_was_opened_on(self):
        whole = highlight(settled(self.terminal(own.NORD), "esc leave", bound=60))
        seat = self.terminal(own.NORD, "orch", "acme")
        seat.type(TYPED)
        seat.wait("Ctrl-b m", 60)           # the seat's bar is up: it has the keys
        white = highlight(settled(self.terminal(own.WHITE), "esc leave", bound=60))
        seat.keys("C-b", "m")
        cells = self.popup(settled(seat, "esc leave", bound=60))
        self.assertFalse(grounds(cells) & {ground(own.WHITE), *white})
        self.assertEqual(highlight(cells), whole)
        pane = self.home.tmux("capture-pane", "-p", "-t", "=acme:")
        self.assertEqual(pane.code, 0, pane.err)
        self.assertIn(TYPED, pane.out)


class ByNameOnTmux(ByName, own.OwnColourOnTmux):
    pass


class ByNameOnOlderTmux(ByName, own.OwnColourOnOlderTmux):
    pass


if __name__ == "__main__":
    unittest.main()
