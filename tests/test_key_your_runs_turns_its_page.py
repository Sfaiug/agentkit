"""Before any run `config · your runs` turns its page at both ends: on 100 by 9 cells (three body
lines, where the first row opens under its heading with the team line above the pane) ↑ on the
first row brings the team line with the highlight out and ↓ brings the first row back, lit, and ↓
on the last row turns on to the note's last line, the highlight out, and ↑ back; while turned off
the highlighted row a key that changes the row does nothing, and on 40 by 10 cells (11 under a
team line of two), where the folded first row's first line stays on screen while turned up,
pointing onto its mark stays blank while it is the orchestrator drawn in use (↓ bringing it back)
and highlights the row and brings its folded lines into view when its mark is actionable.  On a pane that holds the whole page ↑ on
the first row and ↓ on the last
change nothing, the row staying lit, as the row a key after them moves to or marks says.
Black-box: `AK_BIN` in a terminal in every colour over a home with no run, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, NOTE_100, NOVA, home_of
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import HEAD, KEYS, ORCH_KEYS, body_lines, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

WHOLE = [
    "Your team now has no task yet", "",
    f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
    f"BUILDER{' ' * 18}{HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}0", "",
    f"REVIEWER{' ' * 17}{HEADS['REVIEWER']}", f"■ Crux 2[ medium{' ' * 13}0", "",
    *NOTE_100,
]
FOLDED_TOP = ["Your team now has no task yet", "", "ORCHESTRATOR", f"● {NOVA} high", "  tasks 0"]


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
        self.config = self.home.path / ".agentkit/config.toml"
        self.term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")

    def point_esc(self, shown, body, tail=KEYS, head=HEAD):
        """Move the pointer onto `esc back` on `shown` and wait for its light, so the next key's
        frame differs from the one before it and cannot match before ak reads the key."""
        self.term.type(f"\x1b[<35;{tail.index('esc back') + 1};{shown.index(tail) + 1}M")
        settled(self.term, [tail], body, tail, head=head)

    def test_on_100_by_9_up_on_the_first_row_brings_the_team_line_and_down_on_the_last_the_note(self):
        self.open((100, 9))
        settled(self.term, WHOLE[3:4], WHOLE[1:4], ORCH_KEYS, head=HEAD)
        shown = settled(self.term, [], WHOLE[:3], ORCH_KEYS, "Up", head=HEAD)
        # no row is on screen here, so pointing at `esc back` lights it without setting `away`
        # (Left reaches _your_runs directly) and Left's own frame puts that light out
        written = self.config.read_bytes()
        self.point_esc(shown, WHOLE[:3], ORCH_KEYS)
        settled(self.term, [], WHOLE[:3], ORCH_KEYS, "Left", head=HEAD)
        self.assertEqual(self.config.read_bytes(), written)
        settled(self.term, WHOLE[3:4], WHOLE[1:4], ORCH_KEYS, "Down", head=HEAD)
        # on 40 by 10 the folded first row's mark stays on screen while turned up; as the
        # orchestrator drawn in use, pointing onto it leaves the page turned up with nothing lit
        self.term.resize(40, 10)
        settled(self.term, FOLDED_TOP[3:5], FOLDED_TOP[1:5], ORCH_KEYS)
        shown = settled(self.term, [], FOLDED_TOP[:4], ORCH_KEYS, "Up")
        self.point_esc(shown, FOLDED_TOP[:4], ORCH_KEYS, head="")
        self.term.type(f"\x1b[<35;1;{shown.index(FOLDED_TOP[3]) + 1}M")
        settled(self.term, [], FOLDED_TOP[:4], ORCH_KEYS)
        settled(self.term, FOLDED_TOP[3:5], FOLDED_TOP[1:5], ORCH_KEYS, "Down")
        self.term.resize(100, 9)
        settled(self.term, WHOLE[3:4], WHOLE[1:4], ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE[4:7], KEYS, "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE[9:12], KEYS, "Down", head=HEAD)
        settled(self.term, [], WHOLE[12:15], ORCH_KEYS, "Down", head=HEAD)
        settled(self.term, [], WHOLE[15:18], ORCH_KEYS, "Down", head=HEAD)
        shown = settled(self.term, [], WHOLE[-3:], ORCH_KEYS, "Down", head=HEAD)
        written = self.config.read_bytes()
        self.point_esc(shown, WHOLE[-3:], ORCH_KEYS)
        settled(self.term, [], WHOLE[-3:], ORCH_KEYS, "Space", head=HEAD)
        self.assertEqual(self.config.read_bytes(), written)
        settled(self.term, [], WHOLE[-6:-3], ORCH_KEYS, "Up", head=HEAD)
        settled(self.term, [], WHOLE[-9:-6], ORCH_KEYS, "Up", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE[9:12], KEYS, "Up", head=HEAD)

    def test_on_a_pane_holding_the_page_up_on_the_first_and_down_on_the_last_change_nothing(self):
        # the frame after ↑ or ↓ there is the one before it: the key after it says where it
        # left the highlight, ↓ on bolt where ↑ moved it nowhere, Space unmarking crux where ↓
        # did not
        self.open((100, 30))
        settled(self.term, WHOLE[3:4], WHOLE, ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE, KEYS, "Up", "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE, KEYS, "Down", head=HEAD)
        crux = "□" + WHOLE[9][1:]
        unmarked = ["Marked together has no task yet", *WHOLE[1:9], crux, "", *MARKED_NOTE_100]
        settled(self.term, [crux], unmarked, KEYS, "Down", "Space", head=HEAD)
        settled(self.term, WHOLE[6:7], unmarked, KEYS, "Up", head=HEAD)

    def test_pointing_at_an_actionable_mark_while_turned_up_brings_its_folded_row_into_view(self):
        # mark another orchestrator so the opening folded row becomes ○ (actionable) and stays first
        # a line taller than 40 by 10, for the marked team's line of two
        self.open((40, 11), teams=[("low", 20, 0, {"orchestrator_effort": "low"})])
        hours = "30.0 h of work and 25.0 h of wait in all"
        settled(self.term, FOLDED_TOP[3:5], [hours, *FOLDED_TOP[1:5]], ORCH_KEYS)
        marked = ["Marked together: 0 of 20 tasks merged,", hours, "", "ORCHESTRATOR",
                  f"○ {NOVA} high", "  tasks 0"]
        self.term.keys("Down", "Space")
        settled(self.term, marked[4:6], marked[1:6], KEYS, "Up")
        shown = settled(self.term, [], marked[:5], ORCH_KEYS, "Up")
        self.term.type(f"\x1b[<35;1;{shown.index(marked[4]) + 1}M")
        settled(self.term, marked[4:6], marked[1:6], KEYS)


if __name__ == "__main__":
    unittest.main()
