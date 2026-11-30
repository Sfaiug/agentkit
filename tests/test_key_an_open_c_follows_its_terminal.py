"""`c` left open follows its terminal's background as the ak screen does, no key pressed: the
terminal turned light, its `›` is in the light shades' accent and the answer is kept; turned
dark again, in the dark shades'.

The owner (20 Nov 2026): "the background of the terminal which the user has in its setting should
be used, and ak just sits on top of that."  Black-box, on the home, the terminal and the helpers
of tests/test_key_an_open_menu_follows_its_terminal.py.  Asserts no duration and no tick count.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_an_open_menu_follows_its_terminal as menus
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import KEPT, Terminal


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AnOpenCFollowsItsTerminal(unittest.TestCase):
    set_background = menus.AnOpenMenuFollowsItsTerminal.set_background
    wait_accent = menus.AnOpenMenuFollowsItsTerminal.wait_accent

    def test_c_follows_light_and_back_to_dark_without_a_key(self):
        with Home() as home:
            Seat(home, "acme")
            Terminal(home, "--help").exit_code()
            self.set_background(home, "#000000")
            menu = Terminal(home, size=(100, 40), env={"COLORTERM": "truecolor"})
            menu.wait("esc leave", 60)
            menu.keys("c")
            menu.wait("esc back", 60)
            for background, accent, kept in ((None, menus.BLACK_ACCENT, "dark 000000"),
                                             ("#ffffff", menus.WHITE_ACCENT, "light ffffff"),
                                             ("#000000", menus.BLACK_ACCENT, "dark 000000")):
                if background is not None:
                    self.set_background(home, background)
                self.assertEqual(self.wait_accent(menu, accent), {accent})
                self.assertEqual((home.path / KEPT).read_text().strip(), kept)


if __name__ == "__main__":
    unittest.main()
