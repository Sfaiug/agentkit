"""A mark on `config · your runs` is the page's own: Space on an unmarked reviewer's
row counts its tasks in every table, the first line then saying `Marked together`, and
config.toml stays byte for byte as it was; after Esc `c` shows the marks it showed before, and
opened again the page starts from them (the owner, 8 Dec 2026: "The two should not be
linked.").  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_your_runs_screen.py's history, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, ORCH_KEYS, TEAMS, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

# echo marked beside crux: its 30 tasks, none live, join the team's and nova's and bolt's
ECHO = "■" + AT_100[12][1:]
MARKED = ["Marked together: 23 of 74 tasks merged, 4.8 h of work and 4.0 h of wait per merged task",
          *AT_100[1:3],
          f"● {NOVA} high     54  33% 22–47           -           -            -  4.5 h  3.8 h      -",
          *AT_100[4:7],
          f"■ Bolt 3 max{' ' * 16}74  31% 22–42                22%      2.5  4.8 h  4.0 h      -",
          *AT_100[8:12], ECHO, "", *MARKED_NOTE_100]



def marks(screen):
    """`c`'s rows of marks on `screen`: each model's, a mark of each role on it."""
    return [line.lstrip("› ") for line in lines(screen) if any(mark in line for mark in "●○■□")]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsMarksAreThePagesOwn(unittest.TestCase):
    def test_a_reviewer_marked_counts_here_alone(self):
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        config = home.path / ".agentkit/config.toml"
        written = config.read_bytes()
        term = Terminal(home, size=(100, 30), env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        before = marks(term.wait("Your runs"))
        term.keys("Escape")
        term.open("Your runs")
        self.assertEqual(last_line(rested(term, AT_100[3:4], AT_100)), ORCH_KEYS)
        rested(term, AT_100[12:13], AT_100, *["Down"] * 5)
        rested(term, [ECHO], MARKED, "Space")
        self.assertEqual(config.read_bytes(), written)
        term.keys("Escape")
        term.wait(lambda screen: "Your runs" in screen and marks(screen) == before)
        self.assertEqual(last_line(rested(term, AT_100[3:4], AT_100, "Enter")), ORCH_KEYS)
        self.assertEqual(config.read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
