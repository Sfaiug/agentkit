"""On a pane narrower than a model's page on `config · your runs`, each pair folds as the three
tables fold: its name on its own line, its numbers under it each with its column's word.  On a
pane shorter than the page, ↑/↓ (k/j and the wheel) turn as far as its first and its last line
with no row highlighted, the key line naming `↑↓ move` there and not on a pane that holds the
page.

Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_a_models_page.py's
histories, with a dead proxy, the highlight read as tests/test_key_your_runs_highlight.py reads
it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_your_runs_a_models_page import BACK, TEAMS, home_of, settled
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import body_lines

MOVE_BACK = "  ↑↓ move   esc back"
BOLT_FOLDED = [
    "WHO IT WORKED WITH",
    "orchestrated by Acme Max high, reviewed",
    "  by Echo medium",
    "  tasks 30  went live 70%",
    "  passed 1st review 50%  reviews 1.8",
    "  time 3.9 h  usage -",
    "orchestrated by Acme Max high, reviewed",
    "  by Crux 2 medium",
    "  tasks 24  went live 75%",
    "  passed 1st review 54%  reviews 1.7",
    "  time 3.7 h  usage -",
    "orchestrated by Acme Max, reviewed by",
    "  Crux 2 medium",
    "  tasks 20  went live 25%",
    "  passed 1st review 15%  reviews 2.6",
    "  time 11.0 h  usage -",
    "orchestrated by Acme Max high, reviewed",
    "  by none",
    "  tasks 3",
]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsAModelsPageFolds(unittest.TestCase):
    def open_bolt(self, size=(40, 40)):
        """`Your runs` on `c` over TEAMS at `size`, moved to Bolt 3 max and its page opened."""
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        term.wait(lambda screen: "REVIEWER" in screen and "p models" in screen)
        shown, _ = read(term.screen(colours=True))
        body = body_lines(shown)
        start = body.index("■ Bolt 3 max")
        bolt = body[start:body.index("□ gale high")]
        rested(term, bolt, body, "Down", "Down")
        return term, bolt, body

    def test_on_40_cells_a_pair_row_folds_as_a_tables_row_does(self):
        term, bolt, body = self.open_bolt((40, 40))
        settled(term, [], BOLT_FOLDED, BACK, "Enter")
        rested(term, bolt, body, "Escape")

    def test_on_a_short_pane_down_brings_its_last_line_and_up_its_first(self):
        term, bolt, body = self.open_bolt((40, 40))
        settled(term, [], BOLT_FOLDED, BACK, "Enter")
        # 12 rows hold 6 body lines: `↑↓ move` appears and ↓/↑ turn to the last and first lines
        term.resize(40, 12)
        settled(term, [], BOLT_FOLDED[:6], MOVE_BACK)
        settled(term, [], BOLT_FOLDED[6:12], MOVE_BACK, "Down")
        settled(term, [], BOLT_FOLDED[12:18], MOVE_BACK, "Down")
        settled(term, [], BOLT_FOLDED[-6:], MOVE_BACK, "Down")
        settled(term, [], BOLT_FOLDED[7:13], MOVE_BACK, "Up")
        settled(term, [], BOLT_FOLDED[1:7], MOVE_BACK, "Up")
        settled(term, [], BOLT_FOLDED[:6], MOVE_BACK, "Up")
        # k/j and the wheel turn the same way
        settled(term, [], BOLT_FOLDED[6:12], MOVE_BACK, "j")
        settled(term, [], BOLT_FOLDED[:6], MOVE_BACK, "k")
        term.type("\x1b[<65;1;1M")
        settled(term, [], BOLT_FOLDED[6:12], MOVE_BACK)
        term.type("\x1b[<64;1;1M")
        settled(term, [], BOLT_FOLDED[:6], MOVE_BACK)
        # on a pane too short for any body line, `↑↓ move` is not named
        term.resize(40, 6)
        settled(term, [], [], BACK)
        # back on a pane that holds the page, `↑↓ move` leaves the key line
        term.resize(40, 40)
        settled(term, [], BOLT_FOLDED, BACK)
        rested(term, bolt, body, "Escape")


if __name__ == "__main__":
    unittest.main()
