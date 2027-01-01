"""`config · your runs` turns its page with the keys alone.  Before any run on 100 by 9 cells (three
body lines, where the first row opens under its heading with the team line above the pane) ↓ brings
each row with its heading, and ↑ on the first row and ↓ on the last change nothing, as on a pane
that holds the whole page, the row staying lit, as the row a key after them moves to or marks says.
On a pane short of three lines ↓ to the last row takes the team line off it and ↑ to the first
brings it back, as ↑ on it does; the pointer onto the first row lights it on a page that stands
still under it, and onto no row puts it out, the next key moving on from there.
The only row there is turns to either end.
Black-box: `AK_BIN` in a terminal in every colour over a home with no run, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, MODELS, NOVA, home_of
from test_key_one_highlight import point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, HEAD, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line

WHOLE = [
    "Your team now has no task yet", "",
    f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
    f"BUILDER{' ' * 18}{HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}0", "",
    f"REVIEWER{' ' * 17}{HEADS['REVIEWER']}", f"■ Crux 2[ medium{' ' * 13}0",
]


def settled(term, rows, body, tail, *keys, head=""):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` with
    key line `tail` and header starting with `head`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail) and reads[-1][0][0].startswith(head))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsTurnsItsPage(unittest.TestCase):
    def open(self, size, teams=()):
        """`Your runs` on `c` over `teams`, drawn in every colour on `size`."""
        self.home = home_of(teams)
        self.addCleanup(self.home.close)
        self.term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Your runs")

    def test_on_100_by_9_each_row_stands_under_its_heading(self):
        self.open((100, 9))
        settled(self.term, WHOLE[3:4], WHOLE[1:4], ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE[4:7], KEYS, "Up", "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE[7:10], KEYS, "Down", head=HEAD)
        settled(self.term, WHOLE[3:4], WHOLE[1:4], ORCH_KEYS, "Down", "Up", "Up", head=HEAD)

    def test_the_only_row_turns_to_the_lines_over_it_and_to_those_under_it(self):
        with patch.dict(MODELS, bolt={**MODELS["bolt"], "exec_effort": ""},
                        crux={**MODELS["crux"], "review_effort": ""}):
            self.open((100, 11))
        over, under = WHOLE[:5], [*WHOLE[3:6], *WHOLE[7:9]]
        for body, *keys in ((over,), (under, "Down"), (over, "Up")):
            settled(self.term, WHOLE[3:4], body, ORCH_KEYS, *keys, head=HEAD)

    def test_on_a_pane_holding_the_page_up_on_the_first_and_down_on_the_last_change_nothing(self):
        # the frame after ↑ or ↓ there is the one before it: the key after it says where it
        # left the highlight, ↓ on bolt where ↑ moved it nowhere, Space unmarking crux where ↓
        # did not
        self.open((100, 30))
        settled(self.term, WHOLE[3:4], WHOLE, ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE, KEYS, "Up", "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE, KEYS, "Down", head=HEAD)
        crux = "□" + WHOLE[9][1:]
        unmarked = ["Marked together has no task yet", *WHOLE[1:9], crux]
        settled(self.term, [crux], unmarked, KEYS, "Down", "Space", head=HEAD)
        settled(self.term, WHOLE[6:7], unmarked, KEYS, "Up", head=HEAD)

    def test_the_pointer_turns_no_page_and_a_key_to_the_first_row_brings_the_team_line(self):
        self.open((100, 16), TEAMS)
        settled(self.term, AT_100[3:4], AT_100[:10], ORCH_KEYS, head=HEAD)
        # another orchestrator marked, so the first row is one the pointer lights
        page = [AT_100[0].replace("Your team now", "Marked together"), *AT_100[1:3],
                "○" + AT_100[3][1:], "●" + AT_100[4][1:], *AT_100[5:]]
        settled(self.term, page[4:5], page[:10], ORCH_KEYS, "Down", "Space", head=HEAD)
        shown = settled(self.term, page[12:], page[3:], KEYS, *["Down"] * 4, head=HEAD)
        self.term.type(point(5, shown.index(page[3]) + 1))
        settled(self.term, page[3:4], page[3:], KEYS, head=HEAD)
        self.term.type(point(5, shown.index("", 3) + 1))
        settled(self.term, page[4:5], page[3:], ORCH_KEYS, "Down", head=HEAD)
        settled(self.term, page[3:4], page[:10], KEYS, "Up", head=HEAD)
        settled(self.term, page[12:], page[3:], KEYS, *["Down"] * 5, head=HEAD)
        self.term.type(point(5, shown.index(page[3]) + 1))      # the first row, ↑ then on it
        settled(self.term, page[3:4], page[:10], KEYS, "Up", head=HEAD)


if __name__ == "__main__":
    unittest.main()
