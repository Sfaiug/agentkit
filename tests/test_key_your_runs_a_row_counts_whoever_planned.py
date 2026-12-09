"""On `config · your runs` a builder's row counts under the marked reviewers and a reviewer's row
under the marked builders, whoever orchestrated, while each orchestrator's row and the first line
count under both the marked builders and reviewers — the first line summing the tasks the
orchestrators' rows share out.  A task whose first run never reached a review has no reviewer's
effort and stays in its builder's row under the reviewer it was assigned.

Black-box: `AK_BIN` in a terminal over a history of two orchestrators with the same builder and
reviewer and one task that never reached a review, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akboards import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_own_tables import MODELS as BASE_MODELS, NOTE_100, NOVA, reviews
from test_key_your_runs_screen import HEAD, KEYS, body_lines, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

MODELS = {**BASE_MODELS, "sage": {"harness": "claude", "label": "Acme Sage 6"}}
SAGE = "Acme Sage 6"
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
# First line sums all 45 (28 live, 123.25 h total, 45 h waiting): Bolt sums all 45, Crux medium
# sums the 44 reviewed (Crux unrecorded holds the 1 unreviewed), Nova sums its 24 and Sage its 21.
AT_100 = [
    "Your team now: 28 of 45 tasks went live, 4.4 h per task live, 1.6 h of it waiting", "",
    f"ORCHESTRATOR{' ' * 13}tasks  went live  in the end  answers in  left out   time  usage",
    f"● {NOVA} high     24        75%           -           -         -  3.7 h      -",
    f"○ {SAGE} high          21        48%           -           -         -  5.7 h      -",
    "",
    f"BUILDER{' ' * 18}tasks  went live  passed 1st review  reviews   time  usage",
    f"■ Bolt 3 max{' ' * 16}45        62%                44%      1.9  4.4 h      -",
    "",
    f"REVIEWER{' ' * 17}tasks  went live  issues  false alarms   time  usage",
    f"■ Crux 2[ medium{' ' * 12}44        64%     1.8            0%  4.3 h      -",
    f"□ Crux 2[{' ' * 20}1",
    "", *NOTE_100,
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
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "p models" in s and "REVIEWER" in s))
        self.assertTrue(shown[0].startswith(HEAD), shown[0])
        return term, shown

    def test_builder_and_reviewer_sum_both_orchestrators_and_each_orchestrator_its_own(self):
        with home_with(TEAMS) as home:
            term, shown = self.open_your_runs(home)
            self.assertEqual((body_lines(shown), last_line(shown)), (AT_100, KEYS))
            # switching the marked orchestrator keeps the first line and every row's counts
            term.keys("Down", "Space")
            marked = lines(term.wait(lambda s: f"● {SAGE} high" in s and "Marked together:" in s))
            self.assertEqual(body_lines(marked), [
                AT_100[0].replace("Your team now", "Marked together"), "",
                AT_100[2], "○" + AT_100[3][1:], "●" + AT_100[4][1:],
                *AT_100[5:-len(NOTE_100)], *MARKED_NOTE_100])

    def test_unreviewed_assigned_effort_and_seatless_task_stay_accounted_for(self):
        # One reviewed task under nova, one blocked before review under sage with assigned
        # reviewer_effort="medium" (matching marked crux medium), and one seatless task
        # (orchestrator None): Your team now matches the orchestrators' rows (2), Bolt counts all
        # 3, Crux medium counts only the 2 reviewed tasks (not the blocked one), and Crux
        # unrecorded holds the 1 blocked task.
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
            self.assertEqual(body[0], "Your team now: 2 tasks")
            rows = {line.rsplit(None, 1)[0].strip(): int(line.rsplit(None, 1)[1])
                    for line in body if line.startswith(("●", "○", "■", "□"))}
            self.assertEqual(rows, {
                f"● {NOVA} high": 1,
                f"○ {SAGE} high": 1,
                "■ Bolt 3 max": 3,
                "■ Crux 2[ medium": 2,
                "□ Crux 2[": 1,
            })


if __name__ == "__main__":
    unittest.main()
