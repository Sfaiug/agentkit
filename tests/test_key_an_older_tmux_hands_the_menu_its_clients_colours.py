"""On a tmux before 3.3 the menu over a seat still draws in its client's colours.

The owner (24 Nov 2026), of the menu in the whole window and over a session: "they should take
the color from the same code"; and on 4 Dec, of NO_COLOR there: "Follow it there too".  A tmux
before 3.3 (`orch.FLOATS`) has no `display-popup -e`, so the key hands the plain popup its
client's terminal name and process through what that tmux has, leaving tmux's and the session's
environment untouched: opened from a terminal with NO_COLOR, no cell of the popup carries a colour
code (while another client on the same seat without it still draws in colour); opened from
TERM=xterm, `›` draws in `1;36` and `esc` in `2`, as the whole window does there.  Black-box on
`AK_BIN` through tests/fixtures/akterm.py, tmux answering `tmux 3.2a` to `-V`; only the popup's
cells are judged.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import colours, ink, look, plain, settled
from fixtures.akterm import SERVER, Terminal
from test_key_the_menu_over_a_seat_draws_in_its_clients_colours import drawn


def popup(rows):
    """The plain popup's cells on a screen of `rows`: its box border and all inside."""
    top = next(at for at, row in enumerate(rows) if "┌" in plain(row))
    bottom = next(at for at, row in enumerate(rows) if "└" in plain(row))
    left, right = plain(rows[top]).index("┌"), plain(rows[top]).index("┐") + 1
    return [row[left:right] for row in rows[top:bottom + 1]]


class OlderTmux:
    """A seat on a tmux answering `tmux 3.2a` to `-V`, and helpers to open menus on it."""

    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        # answer `tmux 3.2a` to `-V`, as tests/test_popup_floats.py does; every other call runs
        # the real tmux through Home's socket guard
        tmux = cls.home.bin / "tmux"
        cls.home.fake("tmux", "#!/bin/sh\n"
                      'if [ "$#" = 1 ] && [ "$1" = "-V" ]; then echo "tmux 3.2a"; exit 0; fi\n'
                      + tmux.read_text().removeprefix("#!/bin/sh\n"))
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
        """The plain popup Ctrl-b m opens over `seat`, its cells once it rests; then let go."""
        seat.keys("C-b", "m")
        cells = popup(settled(seat, "esc leave"))
        seat.keys("Escape")
        seat.wait(lambda screen: "┌" not in screen)
        self.assertNotIn("agentkit", plain(cells[0]))   # plain popup: no title in its border
        return cells


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OlderTmuxClientsColours(OlderTmux, unittest.TestCase):

    def test_under_no_color_no_cell_carries_a_colour_code(self):
        bare, coloured = self.seat(NO_COLOR="1"), self.seat()
        before = {scope: self.home.tmux("show-environment", *scope).out
                  for scope in (("-g",), ("-t", "=acme"))}
        over = self.over(bare)
        self.assertEqual(colours(over), set())
        self.assertEqual(drawn(over), drawn(self.whole(NO_COLOR="1")))
        self.assertNotEqual(colours(self.over(coloured)), set())
        self.assertEqual(colours(self.over(bare)), set())
        after = {scope: self.home.tmux("show-environment", *scope).out
                 for scope in (("-g",), ("-t", "=acme"))}
        self.assertEqual(after, before)

    def test_on_eight_colours_it_draws_as_the_whole_window_does(self):
        whole = self.whole(TERM="xterm")
        over = self.over(self.seat(TERM="xterm"))
        self.assertEqual(ink(look(over, "›")), {"1", "36"})
        self.assertEqual(ink(look(over, "esc", on="esc leave")), {"2"})
        self.assertEqual(drawn(over), drawn(whole))
        self.assertEqual({c for c in colours(over) if not re.fullmatch(r"[34][0-7]", c)}, set())


if __name__ == "__main__":
    unittest.main()
