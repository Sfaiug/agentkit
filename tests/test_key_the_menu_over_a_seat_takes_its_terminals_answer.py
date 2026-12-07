"""The menu over a seat, handed no colour, paints in the look on its terminal's answer.

The owner (20 Nov 2026): "the background of the terminal which the user has in its setting should
be used, and ak just sits on top of that"; and on 24 Nov, of the whole window and the menu inside
a session: "they should take the color from the same code."  Typed in a seat's pane, as `ak
attach`'s help offers it, `ak attach --overlay` is handed no colour, so it paints in the look on
the colour its terminal answers, its highlight where the whole window's is; handed one
(AGENTKIT_BACKGROUND), as Ctrl-b m hands its popup, it paints in that colour's look whatever its
terminal answers, so the popup's frame and menu stay of one read.  Black-box, through
tests/fixtures/akterm.py, whose tmux answers OSC 11 with a pane's `window-style` background.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import look, settled
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal

NORD, HANDED = "#2e3440", "#203040"


def ground(rgb):
    """`#rrggbb` as a cell's look has it for its background."""
    return "48;2;" + ";".join(str(int(rgb[at:at + 2], 16)) for at in (1, 3, 5))


def grounds(rows):
    """The background of every cell of `rows` that has one of its own."""
    return {part for row in rows for _, shown in row for part in shown if part.startswith("48")}


def highlight(rows):
    """The background the highlighted row's `›` stands on."""
    return {part for part in look(rows, "›") if part.startswith("48")}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TakesItsTerminalsAnswer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        Seat(cls.home, "acme")
        Terminal(cls.home, "--help").exit_code()        # the terminals' tmux is up to be set

    def menu(self, background, *args, **env):
        """A menu in a pane whose own background is `background`, once it rests."""
        done = self.home.tmux("set-option", "-g", "window-style", f"bg={background}", server=SERVER)
        self.assertEqual(done.code, 0, done.err)
        term = Terminal(self.home, *args, env={"COLORTERM": "truecolor", **env})
        self.addCleanup(self.home.tmux, "kill-session", "-t", term.pane, server=SERVER)
        return settled(term, "esc leave")

    def over(self, background, **env):
        return self.menu(background, "attach", "--overlay", AGENTKIT_SESSION="acme", **env)

    def test_handed_none_it_paints_in_the_look_on_its_terminals_answer(self):
        whole, over = self.menu(NORD), self.over(NORD)
        self.assertEqual(highlight(over), highlight(whole))
        # every cell on the answer or the highlight: none on the black theme's #000000 or #08305d
        self.assertEqual(grounds(over), {ground(NORD), *highlight(whole)})

    def test_handed_a_colour_it_paints_in_that_colours_look_whatever_it_answers(self):
        over = self.over(NORD, AGENTKIT_BACKGROUND=HANDED[1:])
        whole = self.menu(HANDED)
        self.assertEqual(grounds(over), {ground(HANDED), *highlight(whole)})


if __name__ == "__main__":
    unittest.main()
