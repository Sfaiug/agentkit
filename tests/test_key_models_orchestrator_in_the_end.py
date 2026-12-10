"""`ak models`'s ORCHESTRATOR table shows `in the end` between `went live` and `answers in`: of
what its tasks were for (`runs.seats`' `outcomes`), the share that went live by any task written
for it (`outcomes_live`), as a whole percent, `-` below 20 outcomes, and each orchestrator row of
`ak models --json`'s `own` carries both counts; a narrow terminal folds it as the others, and the
note under the tables names it.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_own_tables.py sets it up,
its `runs` naming a session and plan line as ak keeps them; judged by the output and exit code.
Fails against /bin/false.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akboards import ENV, boards
from test_key_models_orchestrator_columns import shown
from test_key_models_own_tables import NOVA, home_of


def with_lines(tasks, live, line):
    """`home_of` the team now's `tasks` tasks, the first `live` of them live, task n written
    under session `acme` for plan line `line(n)`, none where None."""
    home = home_of([("now", tasks, live, {})])
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        db.execute("ALTER TABLE runs ADD COLUMN session")
        db.execute("ALTER TABLE runs ADD COLUMN plan_line")
        db.executemany("UPDATE runs SET session = 'acme', plan_line = ? WHERE run_id = ?",
                       [(line(n), f"fix-now-{n}") for n in range(tasks)])
    return home


def orchestrators(lines):
    """The ORCHESTRATOR table's heading and first row of `lines`."""
    at = next(i for i, line in enumerate(lines) if line.startswith("ORCHESTRATOR"))
    return lines[at:at + 2]


class ModelsOrchestratorInTheEnd(unittest.TestCase):
    def test_twenty_five_outcomes_twenty_live_show_80_percent(self):
        # 30 tasks for 25 lines, 20 live: the 5 older failed ones were for lines 0-4, which a
        # later task got live, so 20 of 30 tasks went live but 20 of 25 lines did
        with with_lines(30, 20, lambda n: f"Line {n % 25}") as home:
            wide = shown(home)
            folded = shown(home, 40)
            home.write(".agentkit/state/boards.json", boards())
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(orchestrators(wide), [
            f"ORCHESTRATOR{' ' * 13}tasks  went live{' ' * 15}in the end  answers in  left out   work   wait"
            "  usage",
            f"● {NOVA} high     30  67% 49–81  ─────━━•━──         80%           -         -  2.2 h  1.9 h      -"])
        self.assertIn("  in the end 80%  answers in -", folded)
        self.assertEqual(as_json.code, 0, as_json.err)
        self.assertEqual([(row["model"], row["outcomes"], row["outcomes_live"])
                          for row in json.loads(as_json.out)["own"]["orchestrator"]],
                         [("nova", 25, 20)])

    def test_five_outcomes_show_a_dash(self):
        with with_lines(20, 20, lambda n: f"Line {n}" if n < 5 else None) as home:
            self.assertEqual(orchestrators(shown(home))[1],
                             f"● {NOVA} high     20  100% 84–100  ────────━━•           -           -         -"
                             "  1.5 h  1.2 h      -")

    def test_plans_outside_the_marked_builders_and_reviewers_do_not_count(self):
        # 20 failed tasks of the team now, beside 20 live plans for an unmarked builder and 20
        # for an unmarked reviewer: none of those 40 plans counts in nova's row
        teams = [("marked", 20, 0, {})]
        teams.extend((f"builder-{n}", 1, 1, {"executor": "gale",
                                             "session": "acme", "plan_line": f"b-{n}"})
                     for n in range(20))
        teams.extend((f"reviewer-{n}", 1, 1, {"reviewer": "echo",
                                              "session": "acme", "plan_line": f"r-{n}"})
                     for n in range(20))
        with home_of(teams) as home:
            wide = shown(home)
            home.write(".agentkit/state/boards.json", boards())
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        row, = json.loads(as_json.out)["own"]["orchestrator"]
        self.assertEqual((row["tasks"], row["live"], row["outcomes"], row["outcomes_live"]),
                         (20, 0, 0, 0))
        self.assertEqual(orchestrators(wide)[1],
                         f"● {NOVA} high     20      0% 0–16  •━━────────           -           -         -")

    def test_a_marked_team_s_plan_finished_by_an_unmarked_builder_still_counts_live(self):
        # each plan's earliest task ran with the marked builder and reviewer (failed first),
        # and a later task with an unmarked builder finished it: the marked team's row owns the
        # 20 outcomes and counts all 20 live in the end
        teams = [(f"first-{n}", 1, 0, {"started_at": 1, "session": "acme", "plan_line": f"p-{n}"})
                 for n in range(20)]
        teams.extend((f"retry-{n}", 1, 1, {"executor": "gale", "started_at": 2,
                                           "session": "acme", "plan_line": f"p-{n}"})
                     for n in range(20))
        with home_of(teams) as home:
            home.write(".agentkit/state/boards.json", boards())
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        row, = json.loads(as_json.out)["own"]["orchestrator"]
        self.assertEqual((row["tasks"], row["live"], row["outcomes"], row["outcomes_live"]),
                         (20, 0, 20, 20))

    def test_a_plan_started_with_an_unmarked_builder_and_finished_by_the_marked_team_counts(self):
        # an unmarked builder failed first, then the marked builder finished each plan: all 20
        # counted tasks completed distinct plans, so nova counts all 20 outcomes live
        teams = [(f"first-{n}", 1, 0, {"executor": "gale", "started_at": 1,
                                       "session": "acme", "plan_line": f"p-{n}"})
                 for n in range(20)]
        teams.extend((f"finish-{n}", 1, 1, {"started_at": 2,
                                            "session": "acme", "plan_line": f"p-{n}"})
                     for n in range(20))
        with home_of(teams) as home:
            home.write(".agentkit/state/boards.json", boards())
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        row, = json.loads(as_json.out)["own"]["orchestrator"]
        self.assertEqual((row["tasks"], row["live"], row["outcomes"], row["outcomes_live"]),
                         (20, 20, 20, 20))

    def test_a_plan_shared_by_two_orchestrators_belongs_to_the_earliest_task(self):
        # sage started each plan with an unmarked builder, nova retried with the marked builder
        # and failed, and sage finished it with the marked builder: filtering out sage's first
        # builder never transfers the plans to nova; sage still owns all 20 live outcomes
        teams = [(f"{step}-{n}", 1, live, {"orchestrator": orch, "executor": builder,
                                           "started_at": at, "session": "acme",
                                           "plan_line": f"p-{n}"})
                 for n in range(20)
                 for step, orch, builder, at, live in (
                     ("first", "sage", "gale", 1, 0),
                     ("retry", "nova", "bolt", 2, 0),
                     ("finish", "sage", "bolt", 3, 1))]
        with home_of(teams) as home:
            home.write(".agentkit/state/boards.json", boards())
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        rows = {row["model"]: (row["tasks"], row["live"], row["outcomes"], row["outcomes_live"])
                for row in json.loads(as_json.out)["own"]["orchestrator"]}
        self.assertEqual(rows, {"nova": (20, 0, 0, 0), "sage": (20, 20, 20, 20)})

    def test_the_note_names_in_the_end(self):
        with with_lines(20, 20, lambda n: None) as home:
            note = "\n".join(shown(home)[-4:])
        self.assertIn("in the end: what its tasks were for that went live, by any task written "
                      "for it", note)


if __name__ == "__main__":
    unittest.main()
