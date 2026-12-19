"""Ctrl-b m paints the colour of the terminal its seat was opened on.

The owner (24 Nov 2026), of ak in the whole window and opened inside a session: "Have 100%
consistency, they should take the color from the same code."  tmux answers a popup's OSC 11 with
nothing, so the tmux client ak starts for a seat carries what its terminal answered the menu that
opened it, and Ctrl-b m on that client paints that, not the last answer any terminal gave: two
terminals, one on Nord's #2e3440 and one on #ffffff, each opening the seat from ak's screen, the
Nord one first; then over the seat on the Nord one no cell of the popup is on #ffffff or the white
theme's selection, its highlighted row on the background the whole window's highlight takes on
#2e3440; on the white one, the white one's.  The same under a tmux answering `tmux 3.2a` to `-V`.
And the seat's session takes neither answer, though a person's own rule copies every variable a
client was started with into it (`update-environment`): a pane or client started there would.
tmux is reached through a wrapper that waits for it, as a person's own may be.
Black-box on `AK_BIN` through tests/fixtures/akterm.py, whose tmux answers OSC 11 with a pane's
`window-style` background, the seat set up as
tests/test_key_the_menu_over_a_seat_draws_in_its_clients_colours.py and
tests/test_key_an_older_tmux_hands_the_menu_its_kept_colour.py set it up.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import settled
from fixtures.akterm import SERVER, Terminal
import test_key_an_older_tmux_hands_the_menu_its_clients_colours as older
import test_key_the_menu_over_a_seat_draws_in_its_clients_colours as clients
from test_key_the_menu_over_a_seat_takes_its_terminals_answer import ground, grounds, highlight

NORD, WHITE = "#2e3440", "#ffffff"


class OwnColour:
    """Two terminals open the seat from ak's screen, then Ctrl-b m over it on each; `popup` reads
    the popup's cells off a screen, `corner` is its top-left one."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()                        # the seat, as the class mixed in sets it up
        Terminal(cls.home, "--help").exit_code()    # the terminals' tmux is up to be set
        tmux = cls.home.bin / "tmux"                # the client a process below what started it
        cls.home.fake("tmux", tmux.read_text().replace("\nexec ", "\n") + "exit\n")

    def terminal(self, background, *args):
        """A terminal of that background, ak on it run with `args`."""
        on = self.home.tmux("set-option", "-g", "window-style", f"bg={background}", server=SERVER)
        self.assertEqual(on.code, 0, on.err)
        term = Terminal(self.home, *args, size=(100, 30), env={"COLORTERM": "truecolor"})
        self.addCleanup(self.home.tmux, "kill-session", "-t", term.pane, server=SERVER)
        # its own from here on, whatever the next terminal is set to
        own = self.home.tmux("set-option", "-p", "-t", term.pane, "window-style",
                             f"bg={background}", server=SERVER)
        self.assertEqual(own.code, 0, own.err)
        return term

    def opened(self, background):
        """A terminal of that background, once ak on it has opened the seat from its screen, and
        the highlight its whole window draws there."""
        term = self.terminal(background)
        whole = highlight(settled(term, "esc leave", bound=60))
        term.keys("Enter")                  # its highlighted row, the seat
        term.wait("Ctrl-b m", 60)           # the seat's bar is up: it has the keys
        return term, whole

    def test_ctrl_b_m_paints_the_colour_of_the_terminal_the_seat_was_opened_on(self):
        copied = self.home.tmux("set-option", "-g", "update-environment[99]", "*")
        self.assertEqual(copied.code, 0, copied.err)
        opened = {background: self.opened(background) for background in (NORD, WHITE)}
        for background, (term, whole) in opened.items():
            other = WHITE if background == NORD else NORD
            with self.subTest(seen_from=background):
                term.keys("C-b", "m")
                cells = self.popup(settled(term, "esc leave", bound=60))
                # none on the other's colour or highlight: #ffffff's is the white theme's selection
                self.assertFalse(grounds(cells) & {ground(other), *opened[other][1]})
                self.assertEqual(highlight(cells), whole)
                term.keys("Escape")
                term.wait(lambda screen: self.corner not in screen)
        session = self.home.tmux("show-environment", "-t", "=acme")
        self.assertEqual(session.code, 0, session.err)
        for background in (NORD, WHITE):
            self.assertNotIn(background[1:], session.out)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OwnColourOnTmux(OwnColour, unittest.TestCase):
    popup, corner = staticmethod(clients.popup), "╭"

    @classmethod
    def setUpClass(cls):
        clients.ClientsColours.setUpClass.__func__(cls)     # its seat, without its test
        super().setUpClass()


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OwnColourOnOlderTmux(OwnColour, older.OlderTmux, unittest.TestCase):
    popup, corner = staticmethod(older.popup), "┌"


if __name__ == "__main__":
    unittest.main()
