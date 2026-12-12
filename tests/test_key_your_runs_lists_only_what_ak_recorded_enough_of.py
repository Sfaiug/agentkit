"""On `config · your runs` a model not marked as the page opens has a row only at an effort ak
recorded and with 20 tasks or more in the history the page read, whatever is marked; one marked
as it opens keeps its row at the effort it is used at, its few tasks alone.  A builder so left out
still counts in the reviewer's row: over bolt building at max in 30 tasks, at no effort recorded
in 30 and gale at high in 5, each reviewed by crux, the builders' table lists bolt at max alone,
crux's row counting the 60 bolt built and all 65 once no builder is marked; with gale marked in
the config too, gale's row is there and crux's counts all 65.  The note under the tables says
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
from test_key_models_own_tables import MODELS, NOTE_100, NOVA, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import ORCH_KEYS, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

# (name, tasks, of them live, the team), each orchestrated by nova at high and reviewed by crux
TEAMS = [("max", 30, 20, {}), ("none", 30, 10, {"executor_effort": None}),
         ("gale", 5, 5, {"executor": "gale", "executor_effort": "high"})]
BOLT = f"Bolt 3 max{' ' * 16}30  67% 49–81                50%      1.8  2.2 h  1.9 h      -"
# bolt's 60 tasks, 30 live, and with gale's 65, 35 live
BOLTS = {60: ("30 of 60 tasks went live, 3.0 h of work and 2.5 h of wait per task live",
              "60  50% 38–62", "3.0 h  2.5 h", "60  50% 38–62     2.3            0%  3.0 h  2.5 h"),
         65: ("35 of 65 tasks went live, 2.8 h of work and 2.3 h of wait per task live",
              "65  54% 42–65", "2.8 h  2.3 h", "65  54% 42–65     2.2            0%  2.8 h  2.3 h")}


def page(team, tasks, builders, note=NOTE_100):
    """The page: its first line led by `team` over `tasks` (BOLTS), each role's table, nova and
    crux marked, `builders` the builders' rows, then `note`."""
    said, nova, hours, crux = BOLTS[tasks]
    return [f"{team}: {said}", "",
            f"ORCHESTRATOR{' ' * 13}tasks  went live  in the end  answers in  missed asks   work   wait"
            "  usage",
            f"● {NOVA} high     {nova}           -           -            -  {hours}      -", "",
            f"BUILDER{' ' * 18}tasks  went live  passed 1st review  reviews   work   wait  usage",
            *builders, "",
            f"REVIEWER{' ' * 17}tasks  went live  issues  false alarms   work   wait  usage",
            f"■ Crux 2[ medium{' ' * 12}{crux}      -", "", *note]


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

    def test_a_builder_at_no_effort_or_of_few_tasks_has_no_row_and_counts_for_the_reviewer(self):
        term = self.open(page("Your team now", 60, ["■ " + BOLT]))
        # no builder marked constrains nothing: crux counts gale's 5 tasks too
        rested(term, ["□ " + BOLT], page("Marked together", 65, ["□ " + BOLT], MARKED_NOTE_100),
               "Down", "Space")

    def test_a_builder_of_few_tasks_marked_in_the_config_keeps_its_row(self):
        akconfig.write(self.home, {**MODELS, "gale": "codex"}, orchestrator="nova",
                       workers=["bolt", "gale"], reviewers=["crux"])
        self.open(page("Your team now", 65, ["■ " + BOLT, f"■ Gale high{' ' * 18}5"]))


if __name__ == "__main__":
    unittest.main()
