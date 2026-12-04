"""The menu over a seat takes NO_COLOR and COLORTERM from the terminal it was opened from.

The owner (24 Nov 2026), of the menu in the whole window and the one over a session: "Have 100%
consistency, they should take the color from the same code"; and on 4 Dec, of NO_COLOR there:
"Follow it there too [...] without touching the session."  A seat's tmux was started from
somewhere else, so the menu over a seat (Ctrl-b m) and its frame read those two from its own
client's environment, and draw as the whole window draws on that terminal: under NO_COLOR no
colour in any cell of the popup, while a second client on the same seat without it draws in
colour; and on a terminal named `xterm` whose COLORTERM says true colour, the look's own.
Black-box, through tests/fixtures/akterm.py, both menus opened as
tests/test_key_the_menu_over_a_seat_draws_in_its_clients_colours.py opens them; only the popup's
cells are judged, as the pane beneath it and the seat's bar are every client's alike.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import colours, ink, look, plain, settled
from fixtures.akterm import SERVER, Terminal
from test_key_the_menu_over_a_seat_draws_in_its_clients_colours import drawn, popup

ACCENT = {"1", "38;2;77;163;255"}       # `›` in the black theme's accent, as the whole window has it


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class FollowsItsTerminalsNoColor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.home.fake("claude", "#!/bin/sh\nexec sleep 600\n")
        # its tmux starts here, and what that starts with is its popup's: no NO_COLOR, which is
        # the Home's for a piped run
        opened = cls.home.ak("orch", "acme", "--model", "opus", "--workers", "opus", tty=True,
                             env={"NO_COLOR": None})
        assert opened.code == 0, opened.err

    def open(self, *args, **env):
        term = Terminal(self.home, *args, env=env)
        self.addCleanup(self.home.tmux, "kill-session", "-t", term.pane, server=SERVER)
        return term

    def whole(self, **env):
        """How the menu in the whole window of a terminal with that environment draws."""
        return settled(self.open(**env), "esc leave")

    def seat(self, **env):
        """The seat seen from a terminal with that environment, its bar up: it has the keys."""
        seat = self.open("orch", "acme", **env)
        seat.wait("Ctrl-b m")
        return seat

    def over(self, seat):
        """The popup Ctrl-b m opens over `seat`, its cells once it rests; then let go."""
        seat.keys("C-b", "m")
        cells = popup(settled(seat, "esc leave"))
        seat.keys("Escape")
        seat.wait(lambda screen: "╭" not in screen)     # its job ended: the next key is the seat's
        self.assertIn(" agentkit ", plain(cells[0]))
        return cells

    def test_under_no_color_it_draws_none_while_a_client_without_it_draws_in_colour(self):
        bare, coloured = self.seat(NO_COLOR="1"), self.seat()
        over = self.over(bare)
        self.assertEqual(drawn(over), drawn(self.whole(NO_COLOR="1")))
        self.assertEqual(colours(over), set())
        over = self.over(coloured)
        self.assertEqual(ink(look(over, "›")), ACCENT)
        self.assertEqual(ink(look(self.whole(), "›")), ACCENT)
        self.assertNotEqual(colours(over), set())
        self.assertEqual(colours(self.over(bare)), set())       # each popup its own client's

    def test_an_xterm_whose_colorterm_says_true_colour_is_in_the_looks_own(self):
        env = {"TERM": "xterm", "COLORTERM": "truecolor"}
        over, whole = self.over(self.seat(**env)), self.whole(**env)
        self.assertEqual(ink(look(over, "›")), ink(look(whole, "›")))
        self.assertEqual(ink(look(over, "esc", on="esc leave")),
                         ink(look(whole, "esc", on="esc leave")))
        self.assertEqual({c for c in colours(over) if not re.fullmatch(r"[34]8;2;[\d;]+", c)},
                         set())
        self.assertNotEqual(colours(over[:1]), set())   # its frame too, as on 256 colours


if __name__ == "__main__":
    unittest.main()
