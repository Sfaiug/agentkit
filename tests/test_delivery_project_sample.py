"""`ak orch project` ends with the median review rounds of the checkout's last finished tasks.

They are the newest `history.SUMMARY_TASKS` ended tasks, failed ones too, whose launch saved the
checkout, by the name it is filed under, as their project: a worktree since reused for acme
keeps bramble's rounds out of acme's, and stopped, unknown, suites', unfinished and other kinds of
run, and runs recording no project, finish or rounds, count for nothing.  Run records alone answer, so a
history writer holding the database changes nothing; an empty sample prints no line.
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
            "suite": {"notify_sink": "dry-run"}, "no-project": {"project": None},
            "no-finish": {"finished_at": None}, "no-rounds": {"round_summaries": None}}


class ProjectSample(InFlightByRepo):
    def ended(self, name, finished, rounds, **fields):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        run_record.save_state(directory, {
            "run_id": name, "repo": str(self.acme), "project": str(self.acme), "state": "pass",
            "finished_at": finished, "round_summaries": [{"summary": "done"}] * rounds, **fields})

    def project(self, checkout):
        with patch.dict(os.environ, {"COLUMNS": "80"}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", checkout]), 0)
        return out.getvalue().splitlines()

    def test_the_newest_finished_tasks_launched_for_the_checkout(self):
        alias = config.CODE / "acme-alias"     # acme listed twice, the second name a link
        alias.symlink_to(self.acme)
        spare, git_dirs = config.CODE / "spare", orch.git_dirs
        (spare / ".git").mkdir(parents=True)
        self.stack.enter_context(patch.object(orch, "git_dirs", lambda path: (
            (self.acme / ".git").resolve(), True) if Path(path) == spare else git_dirs(path)))
        self.assertIn(orch.checkout_of(spare), (self.acme, alias))  # bramble's worktree, now acme's
        self.ended("bramble", 1000, 5, repo=str(spare), project=str(self.bramble))
        self.ended("alias", 1000, 7, project=str(alias))
        volume = self.root / "volume"         # tmp a link to it, a launch saving either name
        config.TMP.rename(volume)
        config.TMP.symlink_to(volume)
        for n, tmp in enumerate((config.TMP, volume)):
            self.ended(f"smoke{n}", 1000, 99, task=str(tmp / "smoke-1" / "task.md"))
        for name, fields in LEFT_OUT.items():
            self.ended(name, 1000, 99, **fields)
        self.assertEqual(self.project("acme"),
                         ["filed fix-api under acme", "nothing else in flight on acme"])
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
        self.assertEqual(self.project("bramble")[2:], [
            "review rounds on bramble: a median 5 over the last 1 finished task, grouped by",
            "the project path each run recorded"])
        self.assertEqual(self.project("acme-alias")[-2:], [
            "review rounds on acme-alias: a median 7 over the last 1 finished task, grouped",
            "by the project path each run recorded"])


def load_tests(loader, tests, pattern):
    """Only this file's own cases: InFlightByRepo's run from their own file."""
    return unittest.TestSuite(ProjectSample(name) for name in loader.getTestCaseNames(ProjectSample)
                              if name in vars(ProjectSample))


if __name__ == "__main__":
    unittest.main(verbosity=2)
