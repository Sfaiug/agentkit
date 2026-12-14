"""On `config · your runs` a model not marked as the page opens has a row only at an effort ak
recorded and with 20 tasks or more in the history the page read, whatever is marked; one marked
as it opens keeps its row at the effort it is used at, its few tasks alone.  Of bolt's 30 tasks
at max, 30 with no effort recorded and gale's 5 at high, each reviewed by crux, only bolt at
max has a row.  Crux counts those 30 tasks and all 65 once no builder is marked.  With gale
marked in the config too, gale's row is there and crux counts 35.  The note under the tables says
what it says over any history.  Black-box: `AK_BIN` in a terminal in every colour over that
history, written as tests/test_key_models_own_tables.py writes its own, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, NOTE_100, NOVA, REVIEWER_100, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import ORCH_KEYS, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

# (name, tasks, of them live, the team), each orchestrated by nova at high and reviewed by crux;
# gale's recording the model its config.toml entry below names, so marking it counts them
TEAMS = [("max", 30, 20, {}), ("none", 30, 10, {"executor_effort": None}),
         ("gale", 5, 5, {"executor": "gale", "executor_effort": "high",
                         "executor_harness": "codex", "executor_model": "gale"})]
BOLT = f"Bolt 3 max{' ' * 16}30  67% 49–81                50%      1.8  2.2 h  1.9 h      -"
# bolt at max, both marked builders, and all tasks with no builder marked
BOLTS = {30: ("20 of 30 tasks merged, 2.2 h of work and 1.9 h of wait per merged task",
              "30  67% 49–81", "2.2 h  1.9 h", "1.7"),
         35: ("25 of 35 tasks merged, 2.1 h of work and 1.8 h of wait per merged task",
              "35  71% 55–84", "2.1 h  1.8 h", "1.5"),
         65: ("35 of 65 tasks merged, 2.8 h of work and 2.3 h of wait per merged task",
              "65  54% 42–65", "2.8 h  2.3 h", "2.2")}


def page(team, tasks, builders, note=NOTE_100):
    """The page: its first line led by `team` over `tasks` (BOLTS), each role's table, nova and
    crux marked, `builders` the builders' rows, then `note`."""
    said, merged, hours, issues = BOLTS[tasks]
    return [f"{team}: {said}", "",
            f"ORCHESTRATOR{' ' * 13}tasks     merged  plan lines  answers in  missed asks   work   wait"
            "  usage",
            f"● {NOVA} high     {merged}           -           -            -  {hours}      -", "",
            f"BUILDER{' ' * 18}tasks     merged  passed 1st review  reviews   work   wait  usage",
            *builders, "",
            REVIEWER_100,
            f"■ Crux 2[ medium{' ' * 12}{merged}     {issues}           -           0%  {hours}      -",
            "", *note]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsListsOnlyWhatAkRecordedEnoughOf(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open(self, body):
        """`Your runs` on `c`, on 100 by 30 cells, showing `body`, the highlight on its first
        row."""
        term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        self.assertEqual(last_line(rested(term, body[3:4], body)), ORCH_KEYS)
        return term

    def test_hidden_builders_count_for_the_reviewer_once_no_builder_is_marked(self):
        term = self.open(page("Your team now", 30, ["■ " + BOLT]))
        rested(term, ["□ " + BOLT], page("Marked together", 65, ["□ " + BOLT], MARKED_NOTE_100),
               "Down", "Space")

    def test_a_builder_of_few_tasks_marked_in_the_config_keeps_its_row(self):
        akconfig.write(self.home, {**MODELS, "gale": "codex"}, orchestrator="nova",
                       workers=["bolt", "gale"], reviewers=["crux"])
        self.open(page("Your team now", 35, ["■ " + BOLT, f"■ Gale high{' ' * 18}5"]))


if __name__ == "__main__":
    unittest.main()
