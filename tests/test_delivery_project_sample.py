"""`ak orch project` ends with the median review rounds of the checkout's last finished tasks.

They are the newest `history.SUMMARY_TASKS` ended tasks, failed ones too, whose run recorded the
checkout's own path as its project: a worktree since reused for acme keeps bramble's rounds out
of acme's, and stopped, unknown, suites', unfinished and other kinds of run, and runs recording
no project, finish or rounds, count for nothing.  Run records alone answer, so a history writer
holding the database changes nothing; an empty sample prints no line.
Offline: InFlightByRepo's invented checkouts and seats, with saved run records.
"""

from contextlib import nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from test_in_flight_by_repo import InFlightByRepo
from agentkit import config, history, orch
from agentkit import record as run_record

# each would be acme's newest task, of 99 rounds, but for what it differs in
LEFT_OUT = {"stopped": {"state": "stopped"}, "unknown": {"state": "unknown"},
            "unfinished": {"state": "exhausted"}, "repair": {"repair": True},
            "no-project": {"repo": None}, "no-finish": {"finished_at": None},
            "no-rounds": {"round_summaries": None}}


class ProjectSample(InFlightByRepo):
    def ended(self, name, finished, rounds, **fields):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        run_record.save_state(directory, {
            "run_id": name, "repo": str(self.acme.resolve()), "state": "pass", "finished_at": finished,
            "round_summaries": [{"summary": "done"}] * rounds, **fields})

    def project(self, checkout):
        with patch.dict(os.environ, {"COLUMNS": "80"}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", checkout]), 0)
        return out.getvalue().splitlines()

    def test_the_newest_finished_tasks_recorded_on_the_checkout(self):
        spare, git_dirs = config.CODE / "spare", orch.git_dirs
        (spare / ".git").mkdir(parents=True)
        self.stack.enter_context(patch.object(orch, "git_dirs", lambda path: (
            (self.acme / ".git").resolve(), True) if Path(path).resolve() == spare.resolve() else git_dirs(path)))
        self.assertEqual(orch.checkout_of(spare), self.acme)    # bramble's worktree, now acme's
        self.ended("bramble", 1000, 99, repo=str(spare))
        self.ended("suite", 1000, 99, task=str(config.TMP / "smoke-1" / "task.md"))
        for name, fields in LEFT_OUT.items():
            self.ended(name, 1000, 99, **fields)
        self.ended("oldest", 0, 99)
        for n in range(1, history.SUMMARY_TASKS + 1):
            self.ended(f"r{n}", n, 1 if n % 2 else 3, state=("pass", "fail", "error")[n % 3])
        self.add_run("going", "design", self.acme, "app.py")
        for busy in (nullcontext(), patch.object(sqlite3, "connect", side_effect=(
                sqlite3.OperationalError("database is locked")))):
            with busy:
                self.assertEqual(self.project("acme"), [
                    "filed fix-api under acme", "in flight on acme, plan around it:",
                    "  design", "    changing: app.py",
                    "review rounds on acme: a median 2 over the last 20 finished tasks, grouped by",
                    "the project path each run recorded"])
        self.assertEqual(self.project("bramble"),
                         ["filed fix-api under bramble", "nothing else in flight on bramble"])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: InFlightByRepo's run from their own file."""
    return unittest.TestSuite(ProjectSample(name) for name in loader.getTestCaseNames(ProjectSample)
                              if name in vars(ProjectSample))


if __name__ == "__main__":
    unittest.main(verbosity=2)
