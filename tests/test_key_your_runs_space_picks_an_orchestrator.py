"""On `config · your runs · new seats` Space on an orchestrator's row does what Space does on that
model's orchestrator mark on `c`: one not in use becomes [defaults]' orchestrator at once, its row
marked, the page then counting for the team as it now is and the highlight on that row; on the one
in use it does nothing and says nothing, the page and config.toml as they were.  Black-box:
`AK_BIN` in a terminal in every colour over a history nova and echo each orchestrated, written as
tests/test_key_models_own_tables.py writes its own, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, NOTE_100, NOVA, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import KEYS, last_line

# nova's 24 tasks, 18 of them live, and echo's 20, 10 live, each orchestrating bolt and crux
TEAMS = [("now", 24, 18, {}), ("echo", 20, 10, {"orchestrator": "echo"})]
HEADS = [f"ORCHESTRATOR{' ' * 13}tasks  went live  in the end  answers in  left out   time"
         "  usage",
         f"BUILDER{' ' * 18}tasks  went live  passed 1st review  reviews   time  usage",
         f"REVIEWER{' ' * 17}tasks  went live  issues  false alarms   time  usage"]
NOVA_ROW = f"{NOVA} high     24        75%           -           -         -  3.7 h      -"
ECHO_ROW = f"echo high{' ' * 17}20        50%           -           -         -  5.5 h      -"


def page(team, orchestrators, bolt, crux):
    """The page on 100 cells: the team line, then the three tables' rows."""
    return [team, "", HEADS[0], *orchestrators, "", HEADS[1], f"■ Bolt 3 max{' ' * 16}{bolt}", "",
            HEADS[2], f"■ Crux 2[ medium{' ' * 12}{crux}", "", *NOTE_100]


ON_NOVA = page("Your team now: 18 of 24 tasks went live, 3.7 h per task live, 1.3 h of it waiting",
               [f"● {NOVA_ROW}", f"○ {ECHO_ROW}"],
               "24        75%                54%      1.7  3.7 h      -",
               "24        75%     1.4            0%  3.7 h      -")
ON_ECHO = page("Your team now: 10 of 20 tasks went live, 5.5 h per task live, 2.0 h of it waiting",
               [f"● {ECHO_ROW}", f"○ {NOVA_ROW}"],
               "20        50%                35%      2.1  5.5 h      -",
               "20        50%     2.3            0%  5.5 h      -")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsSpacePicksAnOrchestrator(unittest.TestCase):
    def setUp(self):
        """`r your runs` on `c` over TEAMS, nova [defaults]' orchestrator and echo at high, on 100
        by 30 cells, the highlight on nova's row."""
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        akconfig.write(self.home, {**MODELS, "echo": {**MODELS["echo"], "effort": "high"}},
                       orchestrator="nova", workers=["bolt"], reviewers=["crux"])
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys("r")
        self.assertEqual(last_line(rested(self.term, ON_NOVA[3:4], ON_NOVA)), KEYS)

    def test_space_on_the_one_not_in_use_makes_it_new_seats_orchestrator(self):
        rested(self.term, ON_NOVA[4:5], ON_NOVA, "Down")
        rested(self.term, ON_ECHO[3:4], ON_ECHO, "Space")
        self.assertEqual(akconfig.read(self.home)["defaults"]["orchestrator"], "echo")

    def test_space_on_the_one_in_use_leaves_the_page_and_the_config(self):
        written = (self.home.path / ".agentkit/config.toml").read_bytes()
        self.term.keys("Space")
        # the pointer onto echo's row, on the screen's 7th line, moves the highlight there and
        # keeps what Space said under the rows: once it is there, Space was read
        self.term.type("\x1b[<35;10;7M")
        rested(self.term, ON_NOVA[4:5], ON_NOVA)
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
