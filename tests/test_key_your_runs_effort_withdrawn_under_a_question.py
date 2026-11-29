"""On `config · your runs · acme` Space on a row not in use is judged again, its model at the
row's effort, once the restart question it asked is answered: an effort the catalog stopped
listing while the question was up is refused naming both, the seat's record as it was, whether
Restart was picked on its own orchestrator move or the question was a held effort's, dismissed
before a builder or reviewer is marked.  Black-box: `AK_BIN` over seat acme, its pane dead so
each move restarts it, in a terminal in every colour over a history echo ran in at high, written
as tests/test_key_models_own_tables.py writes its own, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, NOVA, home_of, reviews
from test_key_your_runs_highlight import COLOURED, read

ECHO = {"harness": "claude", "model": "echo-2", "label": "Acme Echo", "effort": "low"}
# echo-2 as its harness lists it once the question is up: high no longer
WITHDRAWN = {"asks": 100, "asked": 100,
             "models": [{"id": "echo-2", "label": "Acme Echo", "efforts": ["low", "medium"]}]}
REFUSED = "Acme Echo does not take high"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsEffortWithdrawnUnderAQuestion(unittest.TestCase):
    def answered(self, fields, down, question, *answer, reviewed=reviews):
        """Seat acme's `your runs` over a task the team ran as `fields` record it, nova's effort
        held at xhigh on its page but where echo orchestrates, Space on echo's row at high
        (`down` rows below the first) with the seat's pane dead, the catalog withdrawing high
        while `question` is up, then `answer`: the screen once the question has gone."""
        home = home_of([("other", 1, 1, fields)], reviewed)
        self.addCleanup(home.close)
        akconfig.write(home, {**MODELS, "echo": ECHO}, orchestrator="nova", workers=["bolt"],
                       reviewers=["crux"])
        seat = Seat(home, "acme", model="nova", record={
            "workers": ["bolt"], "reviewers": ["crux"], "efforts": {
                "nova": {"effort": "high"}, "bolt": {"effort": "max"},
                "crux": {"effort": "medium"}}})
        term = Terminal(home, "attach", "--overlay", size=(100, 30),
                        env={**COLOURED, "AGENTKIT_SESSION": "acme"})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("r your runs")
        if fields.get("orchestrator") != "echo":
            term.keys("Right", "Space")
            term.wait(lambda screen: any(NOVA in line and "xhigh" in line
                                         for line in screen.splitlines()))
        term.keys("r")
        row = ("○" if fields.get("orchestrator") else "□") + " Acme Echo high"
        term.wait(row)
        term.keys(*["Down"] * down)
        term.wait(lambda _: any(line.startswith(row)
                                for line in read(term.screen(colours=True))[1]))
        self.assertEqual(home.tmux("respawn-pane", "-k", "-t", seat.pane, "true").code, 0)
        term.wait(lambda _: home.tmux("display-message", "-p", "-t", seat.pane,
                                      "#{pane_dead}").out.strip() == "1")
        term.keys("Space")
        term.wait(lambda screen: question in screen and "× Restart" in screen)
        home.write(".agentkit/state/listings/claude/default.json", WITHDRAWN)
        term.keys(*answer)
        screen = term.wait(lambda screen: "p models" in screen and question not in screen)
        record = json.loads((home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual((record["orchestrator"], record["workers"], record["reviewers"],
                          record["efforts"].get("echo")), ("nova", ["bolt"], ["crux"], None))
        return screen

    def test_restart_onto_an_orchestrator_at_an_effort_withdrawn_is_refused(self):
        self.assertIn(REFUSED, self.answered(
            {"orchestrator": "echo", "orchestrator_effort": "high"}, 1,
            "Restart acme on Acme Echo at high?", "Down", "Enter"))

    def test_a_builder_at_an_effort_withdrawn_is_refused_once_the_held_effort_is_not(self):
        self.assertIn(REFUSED, self.answered(
            {"orchestrator_effort": "xhigh", "executor": "echo", "executor_effort": "high"}, 2,
            f"Restart acme on {NOVA}", "Escape"))

    def test_a_reviewer_at_an_effort_withdrawn_is_refused_once_the_held_effort_is_not(self):
        self.assertIn(REFUSED, self.answered(
            {"orchestrator_effort": "xhigh", "reviewer": "echo"}, 3, f"Restart acme on {NOVA}",
            "Escape", reviewed=lambda run_id, n, live: [(run_id, 1, "high")]))


if __name__ == "__main__":
    unittest.main()
