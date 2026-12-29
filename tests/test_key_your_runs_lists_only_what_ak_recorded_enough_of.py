"""On `config · your runs` a model not marked as the page opens has a row only at an effort ak
recorded and with 20 tasks or more in the history the page read, whatever is marked; one marked
as it opens keeps its row at the effort it is used at, its few tasks alone.  Of bolt's 30 tasks
at max, 30 with no effort recorded and gale's 5 at high, each reviewed by crux, only bolt at
max has a row.  Crux counts those 30 tasks and all 65 once no builder is marked.  With gale
marked in the config too, gale's row is there and crux counts 35.  Black-box: `AK_BIN` in a
terminal in every colour over that history, written as tests/test_key_models_own_tables.py
writes its own, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, home_of
from test_key_your_runs_highlight import COLOURED
from test_key_your_runs_screen import counted

# (name, tasks, of them live, the team), each orchestrated by nova at high and reviewed by crux;
# gale's recording the model its config.toml entry below names, so marking it counts them
TEAMS = [("max", 30, 20, {}), ("none", 30, 10, {"executor_effort": None}),
         ("gale", 5, 5, {"executor": "gale", "executor_effort": "high",
                         "executor_harness": "codex", "executor_model": "gale"})]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsListsOnlyWhatAkRecordedEnoughOf(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open(self, *page):
        """`Your runs` on `c`, on 100 by 30 cells, its first line and rows `page` (`counted`)."""
        term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        counted(term, *page)
        return term

    def test_hidden_builders_count_for_the_reviewer_once_no_builder_is_marked(self):
        term = self.open("Your team now: 20 of 30", "●30 ■30 ■30")
        counted(term, "Marked together: 35 of 65", "●65 □30 ■65", "Down", "Space")

    def test_a_builder_of_few_tasks_marked_in_the_config_keeps_its_row(self):
        akconfig.write(self.home, {**MODELS, "gale": "codex"}, orchestrator="nova",
                       workers=["bolt", "gale"], reviewers=["crux"])
        self.open("Your team now: 25 of 35", "●35 ■30 ■5 ■35")


if __name__ == "__main__":
    unittest.main()
