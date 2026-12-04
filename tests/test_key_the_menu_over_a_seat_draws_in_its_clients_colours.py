"""The menu over a seat draws at as many colours as its client's terminal.

The owner (24 Nov 2026): "depending if I have ak open in the full window, vs have it open whne
inside a session, the colors are different here and there. This should not be."  A seat's tmux
tells every terminal it takes true colour (`orch.tmux_conf`), so the menu over a seat (Ctrl-b m)
is handed the name of its client's terminal and draws as the whole window draws on it: on one
whose entry counts eight colours (TERM=xterm), `›`, `esc` and their ground as there, and its
popup -- the border, the title and all inside -- no colour beyond the eight basic ones.
Black-box, through tests/fixtures/akterm.py, both menus opened as
tests/test_key_a_256_colour_terminal_is_in_the_looks_own.py opens them; only the popup's cells
are judged, as the pane beneath it and the seat's bar are every client's alike.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import colours, ink, look, plain, settled
from fixtures.akterm import Terminal


def popup(rows):
    """The popup's cells on a screen of `rows`: its border with the title in it, and inside."""
    top = next(at for at, row in enumerate(rows) if "╭" in plain(row))
    bottom = next(at for at, row in enumerate(rows) if "╰" in plain(row))
    left, right = plain(rows[top]).index("╭"), plain(rows[top]).index("╮") + 1
    return [row[left:right] for row in rows[top:bottom + 1]]


def drawn(rows):
    """How `rows` draw `›` and `esc`, and the grounds of all their cells."""
    return (look(rows, "›"), look(rows, "esc", on="esc leave"),
            {part for row in rows for _, shown in row for part in shown - ink(shown)})


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ClientsColours(unittest.TestCase):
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
        # a person's own popup, its border and inside, in colours an eight-colour terminal has
        # none of
        for option in ("popup-border-style", "popup-style"):
            styled = cls.home.tmux("set-option", "-g", option, "fg=#414243,bg=#101112")
            assert styled.code == 0, styled.err

    def test_on_eight_colours_it_draws_as_the_whole_window_does_and_its_popup_no_more(self):
        whole = settled(Terminal(self.home, env={"TERM": "xterm"}), "esc leave")
        seat = Terminal(self.home, "orch", "acme", env={"TERM": "xterm"})
        seat.wait("Ctrl-b m")               # its bar is up: the seat has the keys
        seat.keys("C-b", "m")
        over = popup(settled(seat, "esc leave"))
        self.assertIn(" agentkit ", plain(over[0]))
        self.assertEqual(drawn(over), drawn(whole))
        self.assertEqual({c for c in colours(over) if not re.fullmatch(r"[34][0-7]", c)}, set())


if __name__ == "__main__":
    unittest.main()
