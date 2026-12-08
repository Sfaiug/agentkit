"""On `config · your runs · new seats` Space on a row flips the page's own mark of it, at the
row's own effort: an orchestrator's row takes the one orchestrator mark, a builder's or
reviewer's is marked or unmarked, any row, a model config.toml no longer holds too, and the page
then counts for the team so marked, its first line saying `Marked together`, the highlight on
the row it was on, though the rows above it go; config.toml stays byte for byte as it was.  The
key line reads `↑↓ move   ␣ mark   ⏎ open   p models   esc back`.  Black-box: `AK_BIN` in a
terminal in every colour over tests/test_key_models_own_tables.py's history, with a dead proxy,
the highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS, NOTE_100, NOVA, TEAMS, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import AT_100, KEYS, last_line


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsSpaceMarks(unittest.TestCase):
    def setUp(self):
        """`r your runs` on `c` over TEAMS, on 100 by 30 cells, the highlight on its first row."""
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.written = self.config.read_bytes()
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys("r")
        self.assertEqual(last_line(rested(self.term, AT_100[3:4], AT_100)), KEYS)

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)

    def test_the_only_builder_unmarked_leaves_a_team_with_none(self):
        rested(self.term, AT_100[7:8], AT_100, "Down", "Down")
        # no task had no builder; bolt's and gale's rows count the teams beside nova and crux
        bolt = "□" + AT_100[7][1:]
        rested(self.term, [bolt], [
            "Marked together has no task yet", "",
            f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
            *AT_100[6:7], bolt, *AT_100[8:10],
            f"REVIEWER{' ' * 17}{HEADS['REVIEWER']}", f"■ Crux 2[ medium{' ' * 13}0",
            "", *NOTE_100], "Space")

    def test_a_model_no_longer_configured_is_marked_at_its_rows_effort(self):
        rested(self.term, AT_100[8:9], AT_100, *["Down"] * 3)
        # gale's 19 tasks at high, 10 live, join the team's beside bolt's
        gale = "■" + AT_100[8][1:]
        rested(self.term, [gale], [
            "Marked together: 33 of 63 tasks went live, 5.2 h per task live, 1.9 h of it waiting",
            "", AT_100[2],
            f"● {NOVA} high     43        65%           -           -         -   4.2 h      -",
            *AT_100[4:8], gale, "", AT_100[10],
            f"■ Crux 2[ medium{' ' * 12}63        52%     2.2            0%  5.2 h      -",
            AT_100[12], "", *NOTE_100], "Space")

    def test_an_orchestrators_row_of_no_effort_recorded_takes_the_mark(self):
        # nova where no effort was recorded: those 20 tasks alone, 5 live, beside bolt and crux
        nova = f"● {NOVA}          20        25%           -           -         -  11.0 h      -"
        rested(self.term, AT_100[4:5], AT_100, "Down")
        rested(self.term, [nova], [
            "Marked together: 5 of 20 tasks went live, 11.0 h per task live, 4.0 h of it waiting",
            "", AT_100[2], nova, "○" + AT_100[3][1:], "",
            f"BUILDER{' ' * 18}tasks  went live  passed 1st review  reviews    time  usage",
            f"■ Bolt 3 max{' ' * 16}20        25%                15%      2.6  11.0 h      -", "",
            f"REVIEWER{' ' * 17}tasks  went live  issues  false alarms    time  usage",
            f"■ Crux 2[ medium{' ' * 12}20        25%     3.2            0%  11.0 h      -",
            "", *NOTE_100], "Space")


if __name__ == "__main__":
    unittest.main()
