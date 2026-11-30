"""Before any run `config · your runs` turns its page at both ends: on 100 by 9 cells (three body
lines, where the first row opens under its heading with the team line above the pane) ↑ on the
first row brings the team line with the highlight out and ↓ brings the first row back, lit, and ↓
on the last row turns on to the note's last line, the highlight out, and ↑ back; while turned off
the highlighted row a key that changes the row does nothing, and on 40 by 11 cells, where the
folded first row's first line stays on screen while turned up, moving the pointer onto that row
still highlights it.  On a pane that holds the whole page ↑ on the first row and ↓ on the last
change nothing, the row staying lit.  Black-box: `AK_BIN` in a terminal in every colour over a
home with no run, with a dead proxy, the highlight read as tests/test_key_your_runs_highlight.py
reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, NOTE_100, NOVA, home_of
from test_key_your_runs_hidden_row import settled
from test_key_your_runs_highlight import COLOURED
from test_key_your_runs_screen import KEYS, KEYS_40

WHOLE = [
    "Your team now has no task yet", "",
    f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
    f"BUILDER{' ' * 18}{HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}0", "",
    f"REVIEWER{' ' * 17}{HEADS['REVIEWER']}", f"■ Crux 2[ medium{' ' * 13}0", "",
    *NOTE_100,
]
FOLDED_TOP = ["Your team now has no task yet", "", "ORCHESTRATOR", f"● {NOVA} high", "  tasks 0"]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsTurnsItsPage(unittest.TestCase):
    def open(self, size):
        """`r your runs` on `c` over a home with no run, drawn in every colour on `size`."""
        self.home = home_of([])
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys("r")

    def point_esc(self, shown, body):
        """Move the pointer onto `esc back` on `shown` and wait for its light, so the next key's
        frame differs from the one before it and cannot match before ak reads the key."""
        self.term.type(f"\x1b[<35;{KEYS.index('esc back') + 1};{shown.index(KEYS) + 1}M")
        settled(self.term, [KEYS], body)

    def test_on_100_by_9_up_on_the_first_row_brings_the_team_line_and_down_on_the_last_the_note(self):
        self.open((100, 9))
        settled(self.term, WHOLE[3:4], WHOLE[1:4])
        shown = settled(self.term, [], WHOLE[:3], "Up")
        # no row is on screen here, so pointing at `esc back` lights it without setting `away`
        # (Left reaches _your_runs directly) and Left's own frame puts that light out
        written = self.config.read_bytes()
        self.point_esc(shown, WHOLE[:3])
        settled(self.term, [], WHOLE[:3], "Left")
        self.assertEqual(self.config.read_bytes(), written)
        settled(self.term, WHOLE[3:4], WHOLE[1:4], "Down")
        # on 40 by 11 the folded first row's mark stays on screen while turned up; pointing onto
        # it still highlights the row
        self.term.resize(40, 11)
        settled(self.term, FOLDED_TOP[3:5], FOLDED_TOP[1:5], tail=KEYS_40[-1])
        settled(self.term, [], FOLDED_TOP[:4], "Up", tail=KEYS_40[-1])
        settled(self.term, FOLDED_TOP[3:5], FOLDED_TOP[1:5], "Down", tail=KEYS_40[-1])
        shown = settled(self.term, [], FOLDED_TOP[:4], "Up", tail=KEYS_40[-1])
        self.term.type(f"\x1b[<35;1;{shown.index(FOLDED_TOP[3]) + 1}M")
        settled(self.term, FOLDED_TOP[3:5], FOLDED_TOP[1:5], tail=KEYS_40[-1])
        self.term.resize(100, 9)
        settled(self.term, WHOLE[3:4], WHOLE[1:4])
        settled(self.term, WHOLE[6:7], WHOLE[4:7], "Down")
        settled(self.term, WHOLE[9:10], WHOLE[9:12], "Down")
        settled(self.term, [], WHOLE[12:15], "Down")
        shown = settled(self.term, [], WHOLE[13:], "Down")
        written = self.config.read_bytes()
        self.point_esc(shown, WHOLE[13:])
        settled(self.term, [], WHOLE[13:], "Space")
        self.assertEqual(self.config.read_bytes(), written)
        settled(self.term, [], WHOLE[10:13], "Up")
        settled(self.term, WHOLE[9:10], WHOLE[9:12], "Up")

    def test_on_a_pane_holding_the_page_up_on_the_first_and_down_on_the_last_change_nothing(self):
        self.open((100, 30))
        shown = settled(self.term, WHOLE[3:4], WHOLE)
        self.point_esc(shown, WHOLE)
        settled(self.term, WHOLE[3:4], WHOLE, "Up")
        # an arrow from `esc back` steps the highlight rather than merely restoring it
        self.point_esc(shown, WHOLE)
        settled(self.term, WHOLE[6:7], WHOLE, "Down")
        settled(self.term, WHOLE[9:10], WHOLE, "Down")
        self.point_esc(shown, WHOLE)
        settled(self.term, WHOLE[9:10], WHOLE, "Down")
        settled(self.term, WHOLE[6:7], WHOLE, "Up")


if __name__ == "__main__":
    unittest.main()
