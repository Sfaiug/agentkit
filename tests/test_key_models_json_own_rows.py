"""`ak models --json` gives each role's models by the tasks they did with the builders and
reviewers now (`own`).
The team now: each role's models [defaults] holds, in the order held, each at the effort a run
launched now records.  A team of the last 30 days (`runs`, tests/
test_key_models_json_counts_tasks_by_team.py) matches the builder or reviewer by model and
effort.  Only a reviewer's unrecorded effort on a task whose first run never reached a review
matches any effort; one reviewed at an unrecorded effort (including a blank) matches only none.
A role's rows: every model held (at its effort now, in use) and every model at an effort that
did that role in the last 30 days, each carrying its `harness`, `model` and `name` (the name
standing in for a model, none for a model's id) and summing the teams it did that role in whose
builder and reviewer, other than its own role, are the team now's — whoever orchestrated for builders and reviewers
(zeros and empty usage where none do, their `usage` role by role and plan by plan, exact, of its
own role only what rows naming its model took, all of it where a name stands in), each
orchestrator row also carrying the `turns`, `turn_seconds`, `checks` and `gaps` of the
`runs.seats` its tasks were orchestrated as, the `outcomes` and `outcomes_live` they own and,
as `team` does, what the own changes of their writers took (`usage_own`,
tests/test_key_a_seats_tasks_carry_its_own_changes.py); those in use first in the order held,
then most tasks across the ledger, model, harness, name and effort (none last).
`team` sums the teams whose builder and reviewer are both the team now's, whoever orchestrated.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_answer.py sets it up, the
runs and their reviews written into the Home's history.db; judged by the output and exit code.
Fails against /bin/false.
"""

from contextlib import closing
import json
import shutil
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, meters
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_json_run_usage import EMPTY, IDLE, TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN

# Each run nova high, bolt max, crux, as RUN in the key of the tasks by team, an hour of build,
# half of review, a quarter of checks and an hour waiting; its first review's effort medium
# unless REVIEWS says otherwise
RUNS = [
    run("fix-api", 1), run("fix-docs", 1, **FAILED),            # the team now's
    run("fix-login", 1, orchestrator_effort=None),              # an orchestrator's unrecorded
    run("fix-cache", 1),                                        # a reviewer's blank, and
    run("fix-menu", 1, **FAILED),                               # one never reviewed
    run("fix-auth", 1, executor="flux", executor_effort="high", reviewer="echo"),
    run("fix-mail", 1, reviewer="echo"),                        # the team now's builder, for echo
    run("fix-ci", 1, executor_effort="low"),                    # held after it, sorted before
    run("fix-cd", 1, executor_effort="high", **FAILED),
    run("fix-cli", 1, executor_effort=None, **FAILED),          # a builder's effort unrecorded
    run("fix-gale", 1, executor="gale", executor_effort="high"),
    run("fix-gale-again", 1, executor="gale", executor_effort="high"),
    run("fix-ash", 1, executor="ash", executor_effort="high", **FAILED),
    run("fix-sage", 1, orchestrator="sage"),
]
REVIEWS = [(row["run_id"], 1, "" if row["run_id"] == "fix-cache" else "medium")
           for row in RUNS if row["run_id"] != "fix-menu"]


def summed(tasks, live, first_pass=None, reviews=None, issues=0, disputed=0, taken_back=0,
           usage=EMPTY):
    return {"tasks": tasks, "live": live,
            "first_pass": tasks if first_pass is None else first_pass, "broke": 0,
            "reviews": tasks if reviews is None else reviews, "issues": issues,
            "disputed": disputed, "taken_back": taken_back,
            "hours": {"build": tasks, "review": tasks / 2, "checks": tasks / 4, "waiting": tasks},
            "usage": usage}


def row(harness, model, effort, in_use, tasks, live, first_pass=None, reviews=None, issues=0,
        **extra):
    # a row given no harness is here a name config.toml holds no entry of, recorded on codex as
    # `history` writes it, standing in for the model codex picked
    return {"harness": harness or "codex", "model": model, "name": None if harness else model,
            "effort": effort, "in_use": in_use,
            **summed(tasks, live, first_pass, reviews, issues, **extra)}


def orch(*args, **extra):
    return {**row(*args, **extra), "usage_own": EMPTY, **IDLE}


def team(*args, **extra):
    return {**summed(*args, **extra), "usage_own": EMPTY}


def own_of(runs, reviews, findings=None):
    with Home() as home:
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, {"nova": "claude", "bolt": {"harness": "codex", "effort": "max",
                                                         "review_effort": "high"},
                              "crux": {"harness": "codex", "effort": "medium"},
                              "dune": {"harness": "codex", "effort": "low"}},
                       orchestrator="nova", workers=["dune", "bolt"],
                       reviewers=["crux", "bolt"])
        history(home, runs, reviews, findings)
        return home.ak("models", "--json", env=ENV)


class ModelsJsonOwnRows(unittest.TestCase):
    def test_each_role_s_rows_with_the_team_now(self):
        done = own_of(RUNS, REVIEWS)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]
        # fix-api, fix-docs, fix-sage, fix-login and the never reviewed fix-menu. fix-cli has no
        # recorded builder effort and fix-cache no recorded review effort: each counts only in
        # that role's row at no effort.
        self.assertEqual(own["team"], team(5, 3, 4, 4))
        self.assertEqual(own["orchestrator"], [
            orch("claude", "nova", "high", True, 3, 1, 2, 2),
            orch("claude", "nova", None, False, 1, 1),
            orch(None, "sage", "high", False, 1, 1)])
        # flux built for echo alone, so its row stays with 0 tasks, and bolt's build for echo is
        # in none of bolt's rows; bolt max counts fix-sage too, and dune, held, did nothing
        self.assertEqual(own["executor"], [
            row("codex", "dune", "low", True, 0, 0),
            row("codex", "bolt", "max", True, 5, 3, 4, 4),
            row(None, "gale", "high", False, 2, 2), row(None, "ash", "high", False, 1, 0),
            row("codex", "bolt", "high", False, 1, 0), row("codex", "bolt", "low", False, 1, 1),
            row("codex", "bolt", None, False, 1, 0), row(None, "flux", "high", False, 0, 0)])
        # a blank effort and none are one row; crux medium counts fix-sage too, and bolt, held for
        # both roles, reviewed nothing
        self.assertEqual(own["reviewer"], [
            row("codex", "crux", "medium", True, 4, 3), row("codex", "bolt", "high", True, 0, 0),
            row("codex", "crux", None, False, 2, 1, 1, 1),
            row(None, "echo", "medium", False, 1, 1)])

    def test_a_role_s_row_sums_first_pass_reviews_and_issues_over_its_teams(self):
        runs = [
            run("fix-api", 1),
            run("fix-docs", 1, orchestrator_effort=None),
            run("fix-cache", 1, **FAILED),
            run("fix-mail", 1, reviewer="echo"),            # another reviewer: outside bolt's row
        ]
        reviews = [
            ("fix-api", 1, "medium", "PASS", 0),
            ("fix-docs", 1, "medium", "FAIL", 2), ("fix-docs", 2, "high", "PASS", 0),
            ("fix-cache", 1, "", "FAIL", 3), ("fix-cache", 2, "", "FAIL", 1),
            ("fix-mail", 1, "medium", "PASS", 5),
        ]
        done = own_of(runs, reviews)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]
        # fix-cache, reviewed at no recorded effort, counts only in crux's row at none
        self.assertEqual(own["team"], team(2, 2, 1, 3, 2))
        self.assertEqual(own["orchestrator"], [
            orch("claude", "nova", "high", True, 1, 1, 1, 1, 0),
            orch("claude", "nova", None, False, 1, 1, 0, 2, 2)])
        self.assertEqual(own["executor"], [
            row("codex", "dune", "low", True, 0, 0),
            row("codex", "bolt", "max", True, 2, 2, 1, 3, 2)])
        self.assertEqual(own["reviewer"], [
            row("codex", "crux", "medium", True, 2, 2, 1, 3, 2),
            row("codex", "bolt", "high", True, 0, 0),
            row("codex", "crux", None, False, 1, 0, 0, 2, 4),
            row(None, "echo", "medium", False, 1, 1, 1, 1, 5)])

    def test_a_role_s_row_sums_disputed_and_taken_back_over_its_teams(self):
        runs = [run("fix-api", 1), run("fix-docs", 1, orchestrator_effort=None),
                run("fix-mail", 1, reviewer="echo")]       # another reviewer: outside bolt's row
        reviews = [(run_id, 1, "medium") for run_id in ("fix-api", "fix-docs", "fix-mail")]
        # each finding answered, `conceded` and `dropped` taken back
        findings = [("fix-api", "upheld"), ("fix-api", "conceded"), ("fix-docs", "dropped"),
                    ("fix-mail", "conceded"), ("fix-mail", "upheld")]
        done = own_of(runs, reviews, findings)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]
        self.assertEqual(own["team"], team(2, 2, disputed=3, taken_back=2))
        self.assertEqual(own["orchestrator"], [
            orch("claude", "nova", "high", True, 1, 1, disputed=2, taken_back=1),
            orch("claude", "nova", None, False, 1, 1, disputed=1, taken_back=1)])
        self.assertEqual(own["executor"], [
            row("codex", "dune", "low", True, 0, 0),
            row("codex", "bolt", "max", True, 2, 2, disputed=3, taken_back=2)])
        self.assertEqual(own["reviewer"], [
            row("codex", "crux", "medium", True, 2, 2, disputed=3, taken_back=2),
            row("codex", "bolt", "high", True, 0, 0),
            row(None, "echo", "medium", False, 1, 1, disputed=2, taken_back=1)])

    def test_a_role_s_row_sums_its_teams_usage(self):
        with Home() as home:
            meter = meters.install(home)
            for suffix in (".sh", ".toml"):
                shutil.copy2(meter.dir / f"echo{suffix}", meter.dir / f"chime{suffix}")
            akconfig.write(
                home, {"nova": {"harness": "echo", "provider": "acme", "effort": "high"},
                       "bolt": {"harness": "chime", "provider": "brine", "effort": "max",
                                "review_effort": "high"},
                       "crux": {"harness": "chime", "provider": "brine", "effort": "medium"},
                       "dune": {"harness": "chime", "provider": "brine", "effort": "low"}},
                orchestrator="nova", workers=["dune", "bolt"], reviewers=["crux", "bolt"],
                providers={provider: {"mode": "subscription", "accounts": ["default"]}
                           for provider in ("acme", "brine")})
            week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
            home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
                provider: {"accounts": {"default": {"meters": [week]}}}
                for provider in ("acme", "brine")}})
            runs = [run("fix-api", 1), run("fix-docs", 1, orchestrator_effort=None),
                    run("fix-mail", 1, reviewer="echo")]   # another reviewer: outside bolt's row
            history(home, runs, [(item["run_id"], 1, "medium") for item in runs])
            turns = []

            def turn(ago, tokens, model, run_id, role, harness="chime"):
                path = home.path / f".agentkit/runs/{run_id}/round-1/{role}-{len(turns)}"
                path.mkdir(parents=True)
                (path / "harness").write_text(harness)
                turns.append((run_id, role, str(path), "default", model,
                              THEN - ago * HOUR, tokens, 0, 0, 0))
            # acme/Max: 100 pts/M (nova high's 10 pts + anvil-9's 2,000 unrated split half each
            # over fix-api and fix-mail); brine/Plus: 100/3 pts/M (fix-api's 10/3 and fix-docs'
            # 20/3 sum exactly to 10 in bolt, crux and team); crux's reviews ran other models
            turn(45, 100_000, "bolt", "fix-api", "executor")
            turn(45, 200_000, "bolt", "fix-docs", "executor")
            turn(35, 500, "bolt-9", "fix-api", "executor")
            turn(35, 1_500, "bolt-9", "fix-docs", "executor")
            turn(35, 60_000, "bolt", "fix-api", "reviewer")
            turn(35, 10_000, "nova", "fix-docs", "reviewer", harness="echo")
            turn(35, 30_000, "bolt", "fix-mail", "executor")
            turn(35, 90_000, "bolt", "fix-mail", "reviewer")
            readings = [
                ("acme", "default", "weekly", 0, THEN + DAY, 7 * DAY, THEN - 50 * HOUR,
                 "probe", "Max", None),
                ("acme", "default", "weekly", 10, THEN + DAY, 7 * DAY, THEN - 40 * HOUR,
                 "probe", "Max", None),
                ("brine", "default", "weekly", 0, THEN + DAY, 7 * DAY, THEN - 50 * HOUR,
                 "probe", "Plus", None),
                ("brine", "default", "weekly", 10, THEN + DAY, 7 * DAY, THEN - 40 * HOUR,
                 "probe", "Plus", None),
            ]
            seats = [
                ("echo:event-0", THEN - 45 * HOUR, 100_000, "default", "nova", "nova", "high"),
                ("echo:event-1", THEN - 35 * HOUR, 2_000, "default", "anvil-9", "nova", "high"),
            ]
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                for table, items in (("meter_readings", readings), ("turn_usage", turns),
                                     ("seat_usage", seats)):
                    db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
                    db.executemany(
                        f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
            done = home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]
        both = {"orchestrator": {"points": {"acme": {"Max": 5}}, "unrated": 1_000},
                "executor": {"points": {"brine": {"Plus": 10}}, "unrated": 2_000},
                "reviewer": {"points": {"brine": {"Plus": 2}, "acme": {"Max": 1}}, "unrated": 0}}
        # a row's own role holds what its model took alone: no other model's points or tokens
        self.assertEqual(own["team"], team(2, 2, usage=both))
        self.assertEqual(own["orchestrator"], [
            orch("echo", "nova", "high", True, 1, 1, usage={
                "orchestrator": {"points": {"acme": {"Max": 5}}, "unrated": 0},
                "executor": {"points": {"brine": {"Plus": 3.33333}}, "unrated": 500},
                "reviewer": {"points": {"brine": {"Plus": 2}}, "unrated": 0}}),
            orch("echo", "nova", None, False, 1, 1, usage={
                "orchestrator": {"points": {}, "unrated": 0},
                "executor": {"points": {"brine": {"Plus": 6.66667}}, "unrated": 1_500},
                "reviewer": {"points": {"acme": {"Max": 1}}, "unrated": 0}})])
        self.assertEqual(own["executor"], [
            row("chime", "dune", "low", True, 0, 0),
            row("chime", "bolt", "max", True, 2, 2, usage={
                **both, "executor": {"points": {"brine": {"Plus": 10}}, "unrated": 0}})])
        self.assertEqual(own["reviewer"], [
            row("chime", "crux", "medium", True, 2, 2, usage={
                **both, "reviewer": {"points": {}, "unrated": 0}}),
            row("chime", "bolt", "high", True, 0, 0),
            row(None, "echo", "medium", False, 1, 1, usage={
                "orchestrator": {"points": {"acme": {"Max": 5}}, "unrated": 1_000},
                "executor": {"points": {"brine": {"Plus": 1}}, "unrated": 0},
                "reviewer": {"points": {"brine": {"Plus": 3}}, "unrated": 0}})])


if __name__ == "__main__":
    unittest.main()
