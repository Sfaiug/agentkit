"""On `config · your runs` one model's row is highlighted, every line of it where the tables
fold: the first orchestrator's as the page opens, ↑/↓ moving it through the three tables' rows
in their order, the key line naming `↑↓ move`.  On a page too short for the tables the
highlighted row stays on it, the first row's page showing the team line and the last's the
note's last line, or where the two pass the page ↓ there turning on to it, the highlight out,
and ↑ back.  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read as the
lines on the theme's selection; fails against /bin/false."""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV
from fixtures.akterm import SERVER, Terminal
from test_key_a_screen_is_painted import BLACK
from test_key_models_own_tables import home_of
from test_key_your_runs_screen import AT_100, AT_40, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import BOLT_40, FULL_40, NOVA_40

SELECTION = tuple(bytes.fromhex(BLACK[2]))      # the highlight at rest, (r, g, b)
COLOURED = {**{name: value for name, value in ENV.items() if name != "NO_COLOR"},
            "COLORTERM": "truecolor"}


def read(screen):
    """A screen captured with its colours: its lines plain, and those with a cell on the
    selection, the background each code leaves carried from cell to cell and line to line."""
    shown, lit, back = [], [], None
    for line in screen.split("\n"):
        on = False
        for part in re.finditer(r"\x1b\[([\d;]*)m|([^\x1b])", line):
            if part[1] is None:
                on = on or back == SELECTION
                continue
            codes = [int(code or 0) for code in part[1].split(";")]
            while codes:
                code = codes.pop(0)
                if code in (0, 49):
                    back = None
                elif code in (38, 48):      # a colour, its numbers after it
                    size = 4 if codes[:1] == [2] else 2
                    back, codes = (tuple(codes[1:size]) if code == 48 else back), codes[size:]
        shown.append(re.sub(r"\x1b\[[\d;]*m", "", line).rstrip())
        lit += [shown[-1]] * on
    return shown, lit


def rested(term, rows, body, *keys):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body`, the
    lines between the rule and the key line."""
    if keys:
        term.keys(*keys)
    reads = []      # what is asserted of the screen is what the wait read
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0])) == (rows, body))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsHighlight(unittest.TestCase):
    def open(self, size):
        """`Your runs` on `c`, drawn in every colour on a terminal of `size`."""
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        self.term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", self.term.pane, "sleep 86400",
                        server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")

    def page(self, rows, body, *keys):
        return rested(self.term, rows, body, *keys)

    def test_it_opens_on_the_first_orchestrator_and_down_moves_to_the_next(self):
        self.open((100, 30))
        self.assertEqual(last_line(self.page(AT_100[3:4], AT_100)), ORCH_KEYS)
        self.page(AT_100[4:5], AT_100, "Down")

    def test_on_a_short_page_the_last_row_shows_the_note_and_the_first_the_team(self):
        # A page that holds both reviewers and the whole note, then one line less.
        room = len(AT_100[11:])
        self.open((100, room + 6))
        rows = [line for line in AT_100 if line.startswith(("●", "○", "■", "□"))]
        self.page(rows[:1], AT_100[:room])
        self.page(rows[-1:], AT_100[11:], *["Down"] * (len(rows) - 1))
        self.term.resize(100, room + 5)
        self.page(rows[-1:], AT_100[12:])
        self.term.resize(100, 14)
        self.page(rows[-1:], AT_100[12:20])
        self.page([], AT_100[-8:], "Down")
        self.page(rows[-1:], AT_100[12:20], "Up")
        self.page(rows[:1], AT_100[:8], *["Up"] * (len(rows) - 1))
        for height, body in ((8, AT_100[2:4]), (12, AT_100[:6])):
            self.term.resize(100, height)
            self.page(rows[:1], body)

    def test_on_40_cells_every_line_of_the_highlighted_row_is_lit(self):
        self.open(FULL_40)
        self.page(NOVA_40, AT_40)
        self.page(BOLT_40, AT_40, "Down", "Down")      # past nova at low, to Bolt 3 max


if __name__ == "__main__":
    unittest.main()
