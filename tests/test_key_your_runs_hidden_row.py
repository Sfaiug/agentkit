"""On `config · your runs` Space acts on the highlighted row, which is on the page at every size: on
40 by 7 cells, which hold no other line of it, Space on a marked reviewer's takes the page's mark
off it, there and back on 100 by 30, config.toml
as it was; on 40 by 6, where the key line's two lines make the draw scroll, the next leaves none of
its lines behind.  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import AT_100, HEAD_40, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import AT_40, CRUX_40, ECHO_40, KEYS_40, counted


def settled(term, rows, body, *keys, tail=KEYS):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` and the
    key line is drawn (distinguishing a redrawn short pane from a cropped tall one)."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsHiddenRow(unittest.TestCase):
    def setUp(self):
        """`Your runs` on `c` over TEAMS, on 100 by 30 cells, the highlight on its first row."""
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Your runs")
        self.assertEqual(last_line(rested(self.term, AT_100[3:4], AT_100)), ORCH_KEYS)

    def test_on_40_by_6_no_line_of_a_draw_that_scrolled_stays_under_the_next(self):
        rested(self.term, AT_100[4:5], AT_100, "Down")
        self.term.resize(40, 6)
        self.term.wait(lambda _: read(self.term.screen(colours=True))[0][1:3]
                       == [AT_40[6], "  ↑ 1 more  ↓ 4 more"])
        self.term.keys("Up")
        shown = []                      # its key line is the last a draw writes
        self.term.wait(lambda _: shown.append(read(self.term.screen(colours=True))[0])
                       or shown[-1][4] == ORCH_KEYS)
        self.assertEqual((shown[-1][0][:len(HEAD_40)], shown[-1][2:4]),
                         (HEAD_40, [AT_40[5], "  ↑ more  ↓ 5 more"]))

    def test_on_40_by_7_the_row_shows_and_space_there_unmarks_it(self):
        written, tail = self.config.read_bytes(), KEYS_40
        rested(self.term, AT_100[12:13], AT_100, *["Down"] * 5)
        self.term.resize(40, 7)
        settled(self.term, ECHO_40[:1], ECHO_40[:1], tail=tail)
        settled(self.term, CRUX_40[:1], CRUX_40[:1], "Up", tail=tail)
        off = ["  □" + CRUX_40[0][3:]]
        settled(self.term, off, off, "Space", tail=tail)
        self.term.resize(100, 30)
        counted(self.term, "Marked together: 23 of 74", "●54 ○20 ■74 □20 □44 □30")
        self.assertEqual(self.config.read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
