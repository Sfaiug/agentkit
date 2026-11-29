"""On `config · your runs · new seats` Space on a row not in use, its model at an effort ak
recorded, has the model run that role at that effort, as its effort cell on `c` sets it, saved
to config.toml at once: a reviewer in use at another effort stays marked, and the page then
counts for the team as it now is, that row in use, the other not, the highlight on it.  An
effort the model does not take is refused in one line naming both, the page and config.toml as
they were.  Black-box: `AK_BIN` in a terminal in every colour over a history crux reviewed in at
medium and at one other effort, written as tests/test_key_models_own_tables.py writes its own,
with a dead proxy, the highlight read as tests/test_key_your_runs_highlight.py reads it; fails
against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOTE_100, NOVA, home_of, reviews
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import KEYS, last_line
from test_key_your_runs_space_picks_an_orchestrator import HEADS

# The team line and the orchestrator's, the builder's and the reviewer's numbers, counting the
# team now's 24 tasks, 18 of them live, crux reviewing at medium; or the other team's 20, 10 live
NOW = ("Your team now: 18 of 24 tasks went live, 3.7 h per task live, 1.3 h of it waiting",
       "24        75%           -           -         -  3.7 h      -",
       "24        75%                54%      1.7  3.7 h      -",
       "24        75%     1.4            0%  3.7 h      -")
OTHER = ("Your team now: 10 of 20 tasks went live, 5.5 h per task live, 2.0 h of it waiting",
         "20        50%           -           -         -  5.5 h      -",
         "20        50%                35%      2.1  5.5 h      -",
         "20        50%     2.3            0%  5.5 h      -")


def crux(mark, effort, team):
    """Crux's row at `effort`, counting `team`'s tasks."""
    return f"{mark} {'Crux 2[ ' + effort:<26}{team[3]}"


def page(team, reviewers):
    """The page on 100 cells, counting `team`'s tasks, the reviewers' rows `reviewers`."""
    return [team[0], "", HEADS[0], f"● {NOVA} high     {team[1]}", "", HEADS[1],
            f"■ {'Bolt 3 max':<26}{team[2]}", "", HEADS[2], *reviewers, "", *NOTE_100]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsSpaceUsesARowsEffort(unittest.TestCase):
    def open(self, effort):
        """`r your runs` on `c` over the team now's tasks and 20 more crux reviewed at `effort`,
        on 100 by 30 cells, the highlight on crux's row at `effort`."""
        def reviewed(run_id, n, live):
            return [(run_id, number, effort if run_id.startswith("fix-other") else was, *rest)
                    for _, number, was, *rest in reviews(run_id, n, live)]
        self.home = home_of([("now", 24, 18, {}), ("other", 20, 10, {})], reviewed)
        self.addCleanup(self.home.close)
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys("r")
        shown = page(NOW, [crux("■", "medium", NOW), crux("□", effort, OTHER)])
        self.assertEqual(last_line(rested(self.term, shown[3:4], shown)), KEYS)
        rested(self.term, shown[10:11], shown, *["Down"] * 3)
        return shown

    def test_space_on_its_row_not_in_use_has_it_review_at_that_effort(self):
        self.open("high")
        rested(self.term, [crux("■", "high", OTHER)],
               page(OTHER, [crux("■", "high", OTHER), crux("□", "medium", NOW)]), "Space")
        written = akconfig.read(self.home)
        self.assertEqual(written["defaults"]["reviewers"], ["crux"])
        self.assertEqual({key: value for key, value in written["models"]["crux"].items()
                          if key.endswith("effort")}, {"effort": "medium", "review_effort": "high"})

    def test_an_effort_its_model_does_not_take_is_refused_naming_both(self):
        shown = self.open("minimal")        # a word crux-2's harness lists no effort as
        written = (self.home.path / ".agentkit/config.toml").read_bytes()
        rested(self.term, shown[10:11], [*shown, "", "  Crux 2[ does not take minimal"], "Space")
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
