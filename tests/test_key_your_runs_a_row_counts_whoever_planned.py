"""On `config · your runs` a builder's row counts under the marked reviewers and a reviewer's row
under the marked builders, whoever orchestrated, while each orchestrator's row and the first line
count under both the marked builders and reviewers.  The first line includes tasks launched
by hand.  A task whose first run never reached a review has no reviewer effort and stays in
its builder's row under the reviewer it was assigned.

Black-box: `AK_BIN` in a terminal over a history of two orchestrators with the same builder and
reviewer and one task that never reached a review, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_own_tables import MODELS as BASE_MODELS, NOVA, reviews
from test_key_your_runs_screen import HEAD, body_lines, counted

MODELS = {**BASE_MODELS, "sage": {"harness": "claude", "label": "Acme Sage 6"}}
# Two orchestrators with the same builder (bolt max) and reviewer (crux medium), plus one task
# under sage blocked before review whose row kept its assigned reviewer_effort ("high"), with no
# review row.
TEAMS = [
    ("nova", 24, 18, {}),
    ("sage", 20, 10, {"orchestrator": "sage"}),
    ("unreviewed", 1, 0, {"orchestrator": "sage", "reviewer_effort": "high",
                          "rounds_used": 0, "reviewer_seconds": 0,
                          "final_state": "blocked", "verdict": None, "changed_lines": None}),
]


def home_with(teams):
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"])
    runs = [run(f"fix-{name}-{n}", n / 24, **(({} if n < live else FAILED) | fields))
            for name, tasks, live, fields in teams for n in range(tasks)]
    reviewed = [review for name, tasks, live, _ in teams if name != "unreviewed"
                for n in range(tasks) for review in reviews(f"fix-{name}-{n}", n, n < live)]
    history(home, runs, reviewed)
    return home


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsRowCountsWhoeverPlanned(unittest.TestCase):
    def open_your_runs(self, home):
        term = Terminal(home, size=(100, 30), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        shown = lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s))
        self.assertTrue(shown[0].startswith(HEAD), shown[0])
        return term, shown

    def test_builder_and_reviewer_sum_both_orchestrators_and_each_orchestrator_its_own(self):
        with home_with(TEAMS) as home:
            term, _ = self.open_your_runs(home)
            counted(term, "Your team now: 28 of 45", "●24 ○21 ■45 ■44")
            # switching the marked orchestrator keeps the first line and every row's counts
            counted(term, "Marked together: 28 of 45", "○24 ●21 ■45 ■44", "Down", "Space")

    def test_unreviewed_assigned_effort_and_seatless_task_stay_accounted_for(self):
        # One reviewed task under nova, one blocked before review under sage with assigned
        # reviewer_effort="medium" (matching marked crux medium), and one seatless task
        # (orchestrator None). Your team now and Bolt count all 3, Crux medium counts the 2
        # reviewed tasks, and neither sage's 1 task nor crux's at no effort recorded has a row.
        teams = [
            ("nova", 1, 1, {}),
            ("unreviewed", 1, 0, {"orchestrator": "sage", "reviewer_effort": "medium",
                                  "rounds_used": 0, "reviewer_seconds": 0,
                                  "final_state": "blocked", "verdict": None,
                                  "changed_lines": None}),
            ("seatless", 1, 1, {"orchestrator": None, "orchestrator_effort": None}),
        ]
        with home_with(teams) as home:
            _, shown = self.open_your_runs(home)
            body = body_lines(shown)
            self.assertEqual(body[0], "Your team now: 3 tasks")
            rows = {line.rsplit(None, 1)[0].strip(): int(line.rsplit(None, 1)[1])
                    for line in body if line.startswith(("●", "○", "■", "□"))}
            self.assertEqual(rows, {
                f"● {NOVA} high": 1,
                "■ Bolt 3 max": 3,
                "■ Crux 2[ medium": 2,
            })


if __name__ == "__main__":
    unittest.main()
