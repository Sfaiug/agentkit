"""A run's row in history records each role's harness and model id and its reviewer's effort.

A run's `runs` row keeps, beside `orchestrator`, `executor`, `reviewer` and the orchestrator's
and executor's efforts, the harness and model id (`config.model_id`: none where the harness
picks) each of the three names runs, and `reviewer_effort`.  The builder's and reviewer's are
written where the builder's effort is, so a handover leaves the model that took over and a run
ended before any review still carries its reviewer's effort; `ak models --json` counts such a
task in a team whose reviewer has that effort.  Of a model its seat ticks at several, they are the
one the launch drew, which each turn runs at.  Black-box: the program `AK_BIN` names runs from
outside through tests/fixtures/akbin.py, on a project from gitrig.py, a seat from akseat.py and
scripted harnesses from fakeadapter.py, judged by history.db and `ak models --json`.
"""

from contextlib import closing
import json
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from fixtures.akseat import Seat
from fixtures.gitrig import Rig

# The quickest ending: the executor's first turn hands in blocked, with nothing to review.
BLOCKED = {"final": "Blocked.", "hand_in": [["blocked", "cannot be done as written"]]}
# The Home's notify sink marks every run a test suite's, which ak never records: this one goes
# without it, as the seat's, and with no webhook configured nothing is posted anywhere.
FROM_THE_SEAT = {"AK_NOTIFY_SINK": None, "AGENTKIT_SESSION": "acme"}

COLUMNS = ("final_state",
           "orchestrator", "orchestrator_effort", "orchestrator_harness", "orchestrator_model",
           "executor", "executor_effort", "executor_harness", "executor_model",
           "reviewer", "reviewer_effort", "reviewer_harness", "reviewer_model")


def read_row(home, run_id):
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(f"SELECT {', '.join(COLUMNS)} FROM runs WHERE run_id=?",
                         (run_id,)).fetchone()
        reviews = db.execute("SELECT COUNT(*) FROM reviews WHERE run_id=?",
                             (run_id,)).fetchone()[0]
    return dict(row), reviews


class ARunRecordsEachRolesModel(unittest.TestCase):
    def test_three_roles_record_their_models_and_a_blocked_task_counts_its_reviewer_effort(self):
        with Home() as home:
            rig = Rig(home, "widgets")
            akconfig.write(
                home,
                {"lead": {"harness": "claude", "model": "acme-lead-1", "effort": "high"},
                 "builder": {"harness": "claude", "model": "acme-build-2",
                             "effort": "medium", "exec_effort": "high"},
                 "judge": {"harness": "codex", "model": "acme-judge-3",
                           "effort": "high", "review_effort": "low"}},
                orchestrator="lead", workers=["builder"], reviewers=["judge"])
            fakeadapter.install(home, claude=BLOCKED, codex="pass")
            Seat(home, "acme", model="lead", cwd=rig.path, planned=True, alive=False,
                 record={"workers": ["builder"], "reviewers": ["judge"],
                         "efforts": {"lead": {"effort": "max"}}})
            task = taskfile.write(home, rig.path, "Add retry file")
            done = home.ak("run", str(task), env=FROM_THE_SEAT, timeout=300)
            run_id = taskfile.only_run(home).name
            row, reviews = read_row(home, run_id)
            counted = home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual(reviews, 0)
        self.assertEqual(row, {
            "final_state": "blocked",
            "orchestrator": "lead", "orchestrator_effort": "max",
            "orchestrator_harness": "claude", "orchestrator_model": "acme-lead-1",
            "executor": "builder", "executor_effort": "high",
            "executor_harness": "claude", "executor_model": "acme-build-2",
            "reviewer": "judge", "reviewer_effort": "low",
            "reviewer_harness": "codex", "reviewer_model": "acme-judge-3"})
        self.assertEqual(counted.code, 0, counted.out + counted.err)
        teams = json.loads(counted.out)["runs"]["teams"]
        self.assertEqual(len(teams), 1, teams)
        self.assertEqual((teams[0]["orchestrator"], teams[0]["executor"], teams[0]["reviewer"],
                          teams[0]["tasks"], teams[0]["reviews"]),
                         ({"name": "lead", "effort": "max",
                           "harness": "claude", "model": "acme-lead-1"},
                          {"name": "builder", "effort": "high",
                           "harness": "claude", "model": "acme-build-2"},
                          {"name": "judge", "effort": "low",
                           "harness": "codex", "model": "acme-judge-3"}, 1, 0))

    def test_a_run_keeps_the_efforts_its_launch_drew(self):
        ticks = {"executor": {"opus": ["low", "medium"]}, "reviewer": {"opus": ["xhigh", "max"]}}
        # Refused for a day, however fast or slow the host, until the test ends it below.
        spent = {"final": "You have hit your usage limit. Try again at {in 86400}.", "exit": 1}
        with Home() as home:
            rig = Rig(home, "widgets")
            akconfig.write(home, {"opus": {"effort": "high"}})
            fake = fakeadapter.install(home, claude=[spent, "work", "pass"])["claude"]
            seat = {"cwd": rig.path, "planned": True, "alive": False}
            Seat(home, "acme", **seat, record={"role_choices": ticks})
            home.ak("run", str(taskfile.write(home, rig.path)), "--no-merge", env=FROM_THE_SEAT, timeout=300)
            Seat(home, "acme", **seat)      # ticked at none of them since
            (home.path / ".agentkit/state/usage.json").unlink()     # what holds the refusal
            run_id = taskfile.only_run(home).name
            done = home.ak("run", "resume", run_id, env=FROM_THE_SEAT, timeout=300)
            turns = [(call["role"], call["argv"][1]) for call in fake.runs()]
            row, _ = read_row(home, run_id)
        self.assertEqual(done.code, 0, done.out + done.err)
        build, review = row["executor_effort"], row["reviewer_effort"]
        self.assertEqual(turns, [("executor", build), ("executor", build), ("reviewer", review)])
        self.assertTrue(build in ticks["executor"]["opus"] and review in ticks["reviewer"]["opus"], row)

    def test_a_name_with_no_model_id_records_its_harness_and_none(self):
        with Home() as home:
            rig = Rig(home, "widgets")
            akconfig.write(
                home,
                {"lead": {"harness": "claude", "model": "default", "effort": "high"},
                 "builder": {"harness": "claude", "model": "", "effort": "high"},
                 "judge": {"harness": "codex", "model": "default", "effort": "medium"}},
                orchestrator="lead", workers=["builder"], reviewers=["judge"])
            fakeadapter.install(home, claude=BLOCKED, codex="pass")
            Seat(home, "acme", model="lead", cwd=rig.path, planned=True, alive=False,
                 record={"workers": ["builder"], "reviewers": ["judge"]})
            task = taskfile.write(home, rig.path, "Add retry file")
            done = home.ak("run", str(task), env=FROM_THE_SEAT, timeout=300)
            row, _ = read_row(home, taskfile.only_run(home).name)
        self.assertEqual(done.code, 1, done.out + done.err)
        self.assertEqual(row, {
            "final_state": "blocked",
            "orchestrator": "lead", "orchestrator_effort": "high",
            "orchestrator_harness": "claude", "orchestrator_model": None,
            "executor": "builder", "executor_effort": "high",
            "executor_harness": "claude", "executor_model": None,
            "reviewer": "judge", "reviewer_effort": "medium",
            "reviewer_harness": "codex", "reviewer_model": None})

    def test_a_handover_records_the_model_that_took_over(self):
        with Home() as home:
            rig = Rig(home, "widgets")
            akconfig.write(
                home,
                {"first": {"harness": "claude", "model": "acme-first-1",
                           "effort": "high", "exec_effort": "max"},
                 "second": {"harness": "codex", "model": "acme-second-2",
                            "effort": "medium", "exec_effort": "low"},
                 "judge_a": {"harness": "codex", "model": "acme-judge-a",
                             "effort": "high", "review_effort": "high"},
                 "judge_b": {"harness": "opencode", "model": "acme-judge-b",
                             "effort": "high", "review_effort": "low"}},
                orchestrator="first", workers=["first", "second"],
                reviewers=["judge_a", "judge_b"])
            fakeadapter.install(home, claude="dead", codex=BLOCKED, opencode="pass")
            task = taskfile.write(home, rig.path, "Add retry file")
            done = home.ak("run", str(task), "--exec", "first", "--review", "judge_a",
                           env={"AK_NOTIFY_SINK": None}, timeout=300)
            self.assertEqual(done.code, 1, done.out + done.err)
            row, _ = read_row(home, taskfile.only_run(home).name)
        self.assertEqual(row, {
            "final_state": "blocked",
            "orchestrator": None, "orchestrator_effort": None,
            "orchestrator_harness": None, "orchestrator_model": None,
            "executor": "second", "executor_effort": "low",
            "executor_harness": "codex", "executor_model": "acme-second-2",
            "reviewer": "judge_b", "reviewer_effort": "low",
            "reviewer_harness": "opencode", "reviewer_model": "acme-judge-b"})


if __name__ == "__main__":
    unittest.main()
