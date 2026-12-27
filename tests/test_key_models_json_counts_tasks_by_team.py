"""`ak models --json` counts the tasks of the last 30 days by the team that did them (`runs`): a
task is a run of kind `task` judged in the window with every later run of its change, stopped
or running too, of the team of its first run (the run its change is named for, whatever start a
relaunch ties with), its orchestrator, executor and reviewer each a model at an effort (the
reviewer's its first review's).  Per team: its tasks, those merged on their first run, those
merged on any, those whose first run's first review (round 1) passed, the reviews of a round
over every run of them, their blocking issues summed, their answered disputes and those the
reviewer took back (`conceded` or `dropped`), the hours every run of them spent, the usage
every run of them took by role (as `runs.usage`, tests/test_key_models_json_run_usage.py), and,
as `orchestrator`, of the `runs.seats` entry of its orchestrator's name and effort (of no name
where it has no effort, whatever name it holds) its tasks over those of every team of that entry,
`unrated` exact as `points`; an entry no team matches is in no team; and beside it what the
own changes of that entry took (`usage_own`, tests/test_key_a_seats_tasks_carry_its_own_changes.py).
A follow-up, a seat's own pull request and a task whose first run ended outside the window, or
recorded no end, count nowhere, nor do its relaunches.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_answer.py sets it up, the
runs and their reviews written into the Home's history.db; judged by the output and exit code.
Fails against /bin/false.
"""

import json
import sqlite3
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_week_meters import HOUR, THEN, TABLES as BASE, WeekMeters
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import EMPTY, IDLE, TABLES

NOW = int(time.time())

# a `seat_usage` table from before it named the orchestrator and effort a seat ran as
METER_TABLES = {**TABLES, "seat_usage": BASE["seat_usage"]}

DAY = 86400
# Each run: an hour of build, half of review, a quarter of checks and an hour waiting,
# a part of it in each of the four waits
RUN = {"run_id": "", "repo": "acme", "kind": "task", "change": None,
       "orchestrator": "nova", "orchestrator_effort": "high", "executor": "bolt",
       "executor_effort": "max", "reviewer": "crux", "final_state": "pass", "verdict": "PASS",
       "rounds_used": 1, "changed_lines": 1, "started_at": 0, "finished_at": 0,
       "executor_seconds": 3600, "reviewer_seconds": 1800, "done_when_seconds": 900,
       "slot_wait_seconds": 360, "suite_wait_seconds": 720, "merge_wait_seconds": 1080,
       "lander_wait_seconds": 1440, "first_review_lines": None}
FAILED = {"final_state": "fail", "verdict": "FAIL", "changed_lines": None}
STOPPED = {"final_state": "stopped", "verdict": None, "changed_lines": None}
RUNNING = {**STOPPED, "final_state": "running", "finished_at": None}


def run(run_id, days_ago, **fields):
    return {**RUN, "run_id": run_id, "started_at": NOW - days_ago * DAY - 600,
            "finished_at": NOW - days_ago * DAY, **fields}


RUNS = [
    run("fix-api", 5),                                  # merged on its first run
    run("write-cache", 4, **FAILED),                    # failed, merged launched again from its
    run("finish-cache", 3, change="write-cache", executor="crux",   # branch by another, started
        started_at=NOW - 4 * DAY - 600),                # when it was
    run("fix-docs", 2, **FAILED),                       # failed
    run("fix-login", 1, executor_effort="low", **FAILED),       # team B's, failed, launched again
    run("fix-login-again", 0.5, change="fix-login", **STOPPED),     # and stopped, and again now
    run("fix-login-now", 0.25, change="fix-login", **RUNNING),
    run("fix-api-again", 1, kind="follow-up"),          # none is a task
    run("acme-pr", 1, kind="seat PR", change="acme/acme#7"),
    run("fix-old", 31),                                 # ended before the window, and so its
    run("fix-old-again", 1, change="fix-old"),          # relaunch
    run("fix-soon", -1 / 24),                           # ends after the window, an hour on
    run("fix-undated", 2, finished_at=None),            # recorded no end, and so its relaunch
    run("fix-undated-again", 1, change="fix-undated"),
]
# the effort of each first run's first review; fix-api's second round is at another
REVIEWS = [("fix-api", 1, "medium"), ("fix-api", 2, "high"), ("write-cache", 1, "medium"),
           ("fix-docs", 1, "medium"), ("fix-login", 1, "medium"), ("fix-old", 1, "medium"),
           ("fix-soon", 1, "medium"), ("fix-undated", 1, "medium")]


def history(home, runs, reviews, findings=None):
    """Write runs with each role's configured model unless the run supplies its own fields.
    Former models ran on codex with the harness picking the model."""
    models = akconfig.read(home)["models"]
    runs = [row.copy() for row in runs]
    for row in runs:
        for role in ("orchestrator", "executor", "reviewer"):
            harness, model = f"{role}_harness", f"{role}_model"
            if row.get(role) and harness not in row and model not in row:
                entry = models.get(row[role], {"harness": "codex"})
                row[harness] = entry["harness"]
                row[model] = None if entry.get("model") == "default" else entry.get("model")
    raw_history(home, runs, reviews, findings)


def raw_history(home, runs, reviews, findings=None):
    """The Home's history.db holding `runs`, in RUN's columns and any other a row names, a review
    per (run_id, round, effort[, verdict, blocking[, harness, model]]) of `reviews`, and, where
    given, a finding per (run_id, outcome) of `findings`."""
    columns = [*RUN, *sorted({column for row in runs for column in row} - RUN.keys())]
    connection = sqlite3.connect(home.path / ".agentkit/history.db")
    with connection:
        connection.execute(f"CREATE TABLE runs ({', '.join(columns)})")
        connection.executemany(f"INSERT INTO runs VALUES ({', '.join('?' * len(columns))})",
                               [tuple(map(row.get, columns)) for row in runs])
        connection.execute("CREATE TABLE reviews (run_id, review_id, harness, model, "
                           "blocking, followup, note, round, verdict, effort)")
        rows = []
        for index, (run_id, round, effort, *rest) in enumerate(reviews):
            verdict = rest[0] if rest else "PASS"
            blocking = rest[1] if len(rest) > 1 else 0
            harness, model = rest[2:] or (None, None)
            rows.append((run_id, f"{run_id}-{index}", harness, model, blocking, round,
                         verdict, effort))
        connection.executemany(
            "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?)", rows)
        if findings is not None:
            connection.execute("CREATE TABLE findings (run_id, review_id, round, path, line, "
                               "handed, kind, proof, commit_exit, base_exit, replayed, reason, "
                               "outcome, at)")
            connection.executemany(
                "INSERT INTO findings VALUES (?, 'r-1', 1, 'a.py', 1, ?, ?, 'p', "
                "NULL, NULL, NULL, NULL, ?, ?)",
                [(run_id, "finding" if outcome is None else "dispute",
                  "finding" if outcome is None else "dispute", outcome, NOW - DAY)
                 for run_id, outcome in findings])
    connection.close()


def team(executor_effort, tasks, first_run, live, runs, first_pass, reviews, issues=0,
         disputed=0, taken_back=0, reviewer_effort="medium", usage=EMPTY, orchestrator="nova",
         orchestrator_effort="high", broke=0):
    """A team's row, its runs from before ak recorded each role's harness and model; each team
    here that took any usage had every task live, which so took it all
    (tests/test_key_models_json_usage_of_live_tasks.py)."""
    unrecorded = {"harness": None, "model": None}
    return {"orchestrator": {"name": orchestrator, "effort": orchestrator_effort, **unrecorded},
            "executor": {"name": "bolt", "effort": executor_effort, **unrecorded},
            "reviewer": {"name": "crux", "effort": reviewer_effort, **unrecorded},
            "tasks": tasks, "first_run": first_run, "live": live,
            "first_pass": first_pass, "broke": broke, "reviews": reviews, "issues": issues,
            "disputed": disputed, "taken_back": taken_back,
            "hours": {"build": runs, "review": runs / 2, "checks": runs / 4, "waiting": runs},
            "usage": usage, "usage_own": EMPTY, "usage_live": usage}


def without_rows(teams):
    """`teams` without each team's breakdowns
    (tests/test_key_models_json_a_team_carries_its_rows.py)."""
    return [{key: value for key, value in row.items()
             if key not in ("sizes", "first_issues", "rounds", "extra_rounds")} for row in teams]


def counted(runs, reviews, findings=None, *, readonly=False):
    with Home() as home:
        fakeadapter.install(home, claude="pass")
        akconfig.write(home, {"mid": {"harness": "claude", "model": "acme-mid-5",
                                      "effort": "low"}})
        raw_history(home, runs, reviews, findings)
        if readonly:
            (home.path / ".agentkit/history.db").chmod(0o444)
        return home.ak("models", "--json", env=ENV)


class ModelsJsonCountsTasksByTeam(unittest.TestCase):
    def test_each_team_s_tasks_first_run_live_and_hours(self):
        done = counted(RUNS, REVIEWS)
        self.assertEqual(done.code, 0, done.err)
        runs = json.loads(done.out)["runs"]
        self.assertEqual(runs["until"] - runs["since"], 30 * DAY)
        self.assertTrue(NOW <= runs["until"] <= time.time())
        self.assertCountEqual(without_rows(runs["teams"]), [
            team("max", 3, 1, 2, 4.0, 3, 4), team("low", 1, 0, 0, 3.0, 1, 1)])

    def test_each_team_s_first_pass_reviews_and_issues(self):
        runs = [
            run("fix-api", 5),
            run("fix-docs", 4),
            run("fix-legacy", 3.5),
            run("write-cache", 3, executor_effort="low", **FAILED),
            run("finish-cache", 2, change="write-cache", executor="crux", landing_breaks=2),
            run("fix-api-again", 1, kind="follow-up"),
        ]
        reviews = [
            ("fix-api", 1, "medium", "PASS", 0),           # first review passed
            ("fix-docs", 1, "medium", "FAIL", 2),          # first failed, second passed; text
            ("fix-docs", 2, "high", "PASS", "two"),        # blocking counts no issues
            ("fix-legacy", None, None, "FAIL", 5),         # no round: counts nothing
            ("fix-legacy", 1, "high", "PASS", 0),          # first review at high
            ("write-cache", 1, "medium", "FAIL", 3),       # relaunch's reviews join its team
            ("finish-cache", 1, "high", "FAIL", 1),
            ("finish-cache", 2, "high", "PASS", 0),
            ("fix-api-again", 1, "medium", "PASS", 4),     # follow-up's reviews in no team
        ]
        done = counted(runs, reviews)
        self.assertEqual(done.code, 0, done.err)
        self.assertCountEqual(without_rows(json.loads(done.out)["runs"]["teams"]), [
            team("max", 2, 2, 2, 2.0, 1, 3, 2),
            team("max", 1, 1, 1, 1.0, 1, 1, 0, reviewer_effort="high"),
            team("low", 1, 0, 1, 2.0, 0, 3, 4, broke=1)])

    def test_each_team_s_disputed_and_taken_back_issues(self):
        runs = [run("fix-api", 3)]
        reviews = [("fix-api", 1, "medium", "FAIL", 4), ("fix-api", 2, "medium", "PASS", 0)]
        findings = [
            ("fix-api", "upheld"), ("fix-api", "conceded"), ("fix-api", "dropped"),
            ("fix-api", None),              # a finding with no outcome counts nothing
            ("fix-api", 1),                 # non-text outcome counts nothing
        ]
        done = counted(runs, reviews, findings)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(without_rows(json.loads(done.out)["runs"]["teams"]), [
            team("max", 1, 1, 1, 1.0, 0, 2, 4, disputed=3, taken_back=2)])

    def test_a_relaunch_s_disputes_join_its_task_s_team_and_a_follow_up_s_are_in_no_team(self):
        runs = [
            run("write-cache", 3, executor_effort="low", **FAILED),
            run("finish-cache", 2, change="write-cache", executor="crux"),
            run("fix-api-again", 1, kind="follow-up"),
        ]
        reviews = [
            ("write-cache", 1, "medium", "FAIL", 2),
            ("finish-cache", 1, "high", "FAIL", 1), ("finish-cache", 2, "high", "PASS", 0),
            ("fix-api-again", 1, "medium", "PASS", 1),
        ]
        findings = [
            ("write-cache", "upheld"),
            ("finish-cache", "conceded"), ("finish-cache", "dropped"),
            ("fix-api-again", "conceded"),
        ]
        done = counted(runs, reviews, findings)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(without_rows(json.loads(done.out)["runs"]["teams"]), [
            team("low", 1, 0, 1, 2.0, 0, 3, 3, disputed=3, taken_back=2)])

    def test_hours_a_sum_overflowed_are_null_in_every_row_holding_them_and_exact_elsewhere(self):
        # one crew's two teams, one of whose builds a REAL sum overflowed
        runs = [run("fix-api", 2, executor_model="bolt-2", executor_seconds=float("inf"),
                    first_review_lines=10),
                *(run(f"fix-{n}", 1 + n / 100, executor_model="bolt-1", executor_seconds=180,
                      first_review_lines=10) for n in range(23))]
        done = counted(runs, [])
        self.assertEqual(done.code, 0, done.err)
        found = json.loads(done.out)["runs"]
        self.assertEqual([[row["hours"]["build"] for row in found[rows]]
                          for rows in ("teams", "crews", "sizes")], [[1.15, None], [None], [None]])

    def test_a_history_with_no_findings_table_gives_zero_disputes(self):
        runs = [run("fix-api", 3)]
        reviews = [("fix-api", 1, "medium", "FAIL", 2), ("fix-api", 2, "medium", "PASS", 0)]
        done = counted(runs, reviews, readonly=True)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(without_rows(json.loads(done.out)["runs"]["teams"]), [
            team("max", 1, 1, 1, 1.0, 0, 2, 2, disputed=0, taken_back=0)])


def took(points=None, unrated=0):
    """A team's usage that took only `points` and `unrated` of its orchestrator's seats."""
    return {**EMPTY, "orchestrator": {"points": points or {}, "unrated": unrated}}


class ModelsJsonTeamUsage(WeekMeters):
    # `seat_as` writes the orchestrator and effort `TABLES` holds; `seat` neither, as `METER_TABLES`
    seat_as, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def teams(self, runs):
        """`runs`, each reviewed once in round 1, and `ak models --json`'s `runs`."""
        raw_history(self.home, runs, [(row["run_id"], 1, "medium") for row in runs])
        return self.answer(TABLES)["runs"]

    def test_each_team_s_usage_sums_its_tasks_and_relaunches_not_follow_ups(self):
        # acme/Max: 100 pts/M for anvil-1; brine/Plus: 100/3 pts/M for bolt-1
        self.read(50, 10)
        self.seat(45, 100_000, model="anvil-1")
        self.read(40, 20)
        self.read(50, 0, plan="Plus", provider="brine")
        self.seat(45, 300_000, model="bolt-1", harness="chime")
        self.read(40, 10, plan="Plus", provider="brine")
        runs = [
            run("fix-api", 5),
            run("fix-docs", 4),
            run("write-cache", 3, executor_effort="low", **FAILED),
            run("finish-cache", 2, change="write-cache", executor="crux"),
            run("fix-quiet", 2, executor_effort="high"),
            run("fix-api-again", 1, kind="follow-up"),
            run("fix-old", 31),
            run("fix-old-again", 1, change="fix-old"),
        ]
        reviews = [(row["run_id"], 1, "medium") for row in runs if row["run_id"] != "finish-cache"]
        # team max: build (10 pts + 2,000 unrated) and review summing exactly to 10 + 1/300
        self.turn(35, (100_000, 0, 0, 0), run_id="fix-api", role="executor")
        self.turn(35, (2_000, 0, 0, 0), model="anvil-9", run_id="fix-api", role="executor")
        self.turn(35, (100_000, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="fix-api", role="reviewer")
        self.turn(35, (200_000, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="fix-docs", role="reviewer")
        self.turn(35, (100, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="fix-docs", role="reviewer")
        # team low: relaunch's build joins write-cache's to sum to 10; its review joins too
        self.turn(35, (100_000, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="write-cache", role="executor")
        self.turn(35, (200_000, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="finish-cache", role="executor")
        self.turn(35, (3_000, 0, 0, 0), model="bolt-9", harness="chime",
                  run_id="finish-cache", role="reviewer")
        # follow-up and out-of-window relaunch: in no team, kept in runs.usage
        self.turn(35, (50_000, 0, 0, 0), run_id="fix-api-again", role="executor")
        self.turn(35, (1_000, 0, 0, 0), model="anvil-9", run_id="fix-api-again", role="executor")
        self.turn(35, (30_000, 0, 0, 0), model="bolt-1", harness="chime",
                  run_id="fix-api-again", role="reviewer")
        self.turn(35, (500, 0, 0, 0), model="bolt-9", harness="chime",
                  run_id="fix-api-again", role="reviewer")
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-old-again", role="executor")
        raw_history(self.home, runs, reviews)
        found = self.answer(METER_TABLES)["runs"]
        self.assertCountEqual(without_rows(found["teams"]), [
            team("max", 2, 2, 2, 2.0, 2, 2, usage={**EMPTY,
                "executor": {"points": {"acme": {"Max": 10}}, "unrated": 2_000},
                "reviewer": {"points": {"brine": {"Plus": 10.0033}}, "unrated": 0}}),
            team("low", 1, 0, 1, 2.0, 1, 1, usage={**EMPTY,
                "executor": {"points": {"brine": {"Plus": 10}}, "unrated": 0},
                "reviewer": {"points": {}, "unrated": 3_000}}),
            team("high", 1, 1, 1, 1.0, 1, 1, usage=EMPTY)])
        self.assertEqual(found["usage"], {
            "executor": {"points": {"acme": {"Max": 17}, "brine": {"Plus": 10}}, "unrated": 3_000},
            "reviewer": {"points": {"brine": {"Plus": 11.0033}}, "unrated": 3_500},
            "orchestrator": {"points": {"acme": {"Max": 10}, "brine": {"Plus": 10}}, "unrated": 0}})

    def test_one_orchestrator_s_seats_divide_over_its_teams_by_their_tasks(self):
        # acme/Max: 100 pts/M for anvil-1; nova at high took 10 points and 2,002 unrated tokens
        self.read(50, 10)
        self.seat_as(45, 100_000, orchestrator="nova", effort="high")
        self.read(40, 20)
        self.seat_as(35, 2_002, model="anvil-9", orchestrator="nova", effort="high")
        found = self.teams([run("fix-api", 5), run("fix-docs", 4), run("fix-cache", 3),
                            run("fix-login", 2, executor_effort="low")])
        # 3/4 and 1/4: 1,501.5 and 500.5 tokens
        self.assertCountEqual(without_rows(found["teams"]), [
            team("max", 3, 3, 3, 3.0, 3, 3, usage=took({"acme": {"Max": 7.5}}, 1_501.5)),
            team("low", 1, 1, 1, 1.0, 1, 1, usage=took({"acme": {"Max": 2.5}}, 500.5))])

    def test_teams_of_no_orchestrator_effort_share_the_seats_of_no_name(self):
        # a blank effort is none recorded
        self.read(50, 10)
        self.seat_as(45, 100_000)                               # no name, no effort: 10 points
        self.read(40, 20)
        self.seat_as(35, 3_000, orchestrator="nova")           # nova's, of no effort
        found = self.teams([run("fix-api", 5, orchestrator_effort=None),
                            run("fix-docs", 4, orchestrator="vega", orchestrator_effort=" "),
                            run("fix-cache", 3, orchestrator="vega", orchestrator_effort=" "),
                            # launched by hand: no seat wrote it, so it takes no share
                            run("fix-manual", 2, orchestrator=None, orchestrator_effort=None)])
        self.assertCountEqual(without_rows(found["teams"]), [
            team("max", 1, 1, 1, 1.0, 1, 1, orchestrator_effort=None,
                 usage=took({"acme": {"Max": 3.33333}})),
            team("max", 2, 2, 2, 2.0, 2, 2, orchestrator="vega", orchestrator_effort=" ",
                 usage=took({"acme": {"Max": 6.66667}})),
            team("max", 1, 1, 1, 1.0, 1, 1, orchestrator=None, orchestrator_effort=None,
                 usage=took())])

    def test_a_seat_s_final_checks_are_the_reviewing_of_all_it_wrote_whoever_checked(self):
        # 400,000 tokens of anvil-1 for 40 points: nova's own 10 to the task of its release and
        # its own change, the 20 its final checks took to its three tasks and the own change
        # alike, and 10 of a seat whose checks alone used any
        self.read(50, 0)
        self.seat_as(45, 100_000, orchestrator="nova", effort="high")
        self.rows["seat_usage"] = [*((*row, None) for row in self.rows["seat_usage"]), *(
            (f"echo:{seat}", THEN - 45 * HOUR, used, "default", "anvil-1", seat, "high",
             "reviewer") for seat, used in (("nova", 200_000), ("vega", 100_000)))]
        self.read(40, 40)
        runs = [run("fix-api", 5, orchestrator_model="anvil-1"),
                *(run(name, 4, executor_effort="low", orchestrator_model="other")
                  for name in ("fix-docs", "fix-cart")),
                run("fix-login", 4, executor_effort="low", orchestrator="vega"),
                run("pr-cache", 3, kind="seat PR", first_review_lines=10,
                    own_orchestrator="nova", own_orchestrator_effort="high")]
        raw_history(self.home, runs, [(row["run_id"], 1, "medium") for row in runs])
        found = self.answer({**TABLES, "seat_usage": TABLES["seat_usage"] + ", role"})["runs"]
        acme = lambda points: {"points": {"acme": {"Max": points}} if points else {}, "unrated": 0}
        self.assertCountEqual([(row["executor"]["effort"], row["usage"]["orchestrator"],
                                row["usage"]["reviewer"]) for row in found["teams"]],
                              [("low", acme(0), acme(10)), ("low", acme(0), acme(10)),
                               ("max", acme(5), acme(5))])
        self.assertEqual([found["own_sizes"][0]["usage"][role] for role in ("orchestrator",
                                                                           "reviewer")],
                         [acme(5), acme(5)])
        # its own turns alone are its seat's; the window's reviewing holds its checks
        self.assertEqual((found["seats"][0]["points"], found["usage"]["orchestrator"],
                          found["usage"]["reviewer"]), (acme(10)["points"], acme(10), acme(30)))

    def test_seats_no_team_matches_stay_in_seats_alone_and_a_team_none_matches_holds_zeros(self):
        self.read(50, 10)
        self.seat_as(45, 100_000, orchestrator="nova", effort="low")
        self.read(40, 20)
        found = self.teams([run("fix-api", 5)])                 # nova at high
        self.assertEqual(without_rows(found["teams"]), [
            team("max", 1, 1, 1, 1.0, 1, 1, usage=took())])
        self.assertEqual(found["seats"], [
            {"name": "nova", "effort": "low", "points": {"acme": {"Max": 10}}, "unrated": 0,
             **IDLE}])


if __name__ == "__main__":
    unittest.main()
