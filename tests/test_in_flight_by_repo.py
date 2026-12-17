"""`ak orch project` shows what is in flight on the checkout, whatever each seat is filed under.

A seat filed under another project that has a going run on this checkout is listed with what
that run changes and its plan lines written on this checkout, never its other lines; a run of a
seat filed here that works on another checkout changes nothing here; a going run launched from
no seat is listed by its id.  One look at ~/code files every seat and run.
Offline: invented checkouts, seat records, plans and runs under a temporary HOME.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.sandbox import Sandbox
from agentkit import config, history, orch, plan
from agentkit import record as run_record

TASK = "---\nfiles: {}\n---\n# t\n"


class InFlightByRepo(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {config.SESSION_ENV: "fix-api"}))
        self.acme, self.bramble = config.CODE / "acme", config.CODE / "bramble"
        for checkout in (self.acme, self.bramble):
            (checkout / ".git").mkdir(parents=True)
        for seat, repo in (("fix-api", None), ("design", self.acme), ("growth", self.bramble)):
            config.save_session(self.cfg, seat, "fable", ["opus"],
                                {"cwd": str(config.CODE), "repo": str(repo) if repo else None})
        # a line names its checkout by path and root commit; these checkouts have no commits
        self.stack.enter_context(patch.object(plan, "place", side_effect=lambda seat, project: (
            Path(project.replace("~", str(Path.home()))) if "/" in project else None)))

    def add_run(self, name, seat, repo, files):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        (directory / "task.md").write_text(TASK.format(files))
        run_record.save_state(directory, {"run_id": name, "launched_session": seat,
                                          "repo": str(repo), "state": "queued"})

    def ended(self, name, finished, rounds, **fields):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        run_record.save_state(directory, {
            "run_id": name, "repo": str(self.acme), "project": str(self.acme), "state": "pass",
            "finished_at": finished, "round_summaries": [{"summary": "done"}] * rounds, **fields})

    def project(self, checkout, columns=80):
        with patch.dict(os.environ, {"COLUMNS": str(columns)}), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", checkout]), 0)
        return out.getvalue().splitlines()

    def line(self, what, checkout):
        return f"- [ ] {what} · check: `true` · {checkout} · written 2026-10-15 12:00\n"

    def test_a_seat_filed_elsewhere_with_a_run_here_is_listed(self):
        config.plan_path("growth").write_text(self.line("removed model loads", self.acme)
                                              + self.line("growth page", self.bramble))
        self.add_run("r1", "growth", self.acme, "config.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme),
                         [("growth", [self.line("removed model loads", self.acme)[6:].strip()],
                           {"config.py"})])

    def test_a_run_on_another_checkout_changes_nothing_here(self):
        self.add_run("r1", "design", self.bramble, "landing.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme), [])

    def test_a_run_launched_from_no_seat_is_listed_by_its_id(self):
        self.add_run("r1", None, self.acme, "app.py")
        self.assertEqual(self.project("acme"), [
            "filed fix-api under acme",
            "in flight on acme, plan around it:",
            "  run r1",
            "    changing: app.py",
        ])

    def test_project_shows_its_own_sizing_history(self):
        self.ended("short", 1, 1, task_words=400, task_points=3)
        self.ended("long", 2, 2, task_words=401)
        self.ended("many", 3, 3, task_points=4)
        self.ended("both", 4, 4, task_words=401, task_points=4)
        self.add_run("going", "design", self.acme, "app.py")
        self.assertEqual(self.project("acme", columns=40), [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  design", "    changing: app.py",
            "review rounds on acme: a median 2.5 over",
            "the last 4 finished tasks, grouped by",
            "the project path each run recorded",
            "  over 400 words: median 3",
            "  over 3 numbered points: median 3.5"])

    def test_project_shows_retained_rounds_when_sqlite_cannot_encode_the_checkout_name(self):
        repo = config.CODE / os.fsdecode(b"acme-caf\xe9")
        (repo / ".git").mkdir(parents=True)
        history.start_run("other", repo="bramble")
        self.assertTrue(history.path().is_file())
        self.ended("completed", 1, 1, repo=str(repo), project=str(repo))
        self.assertIn("a median 1 over the last 1 finished task", " ".join(self.project(repo.name)))

    def test_one_look_at_the_checkouts_files_every_seat_and_run(self):
        # a look for each, asking git about every checkout there, took 18 s on a host with 50
        # seats and 5,000 runs
        for n in range(4):
            self.add_run(f"r{n}", "design", self.acme, f"f{n}.py")
        looks, listed = [], orch.listed
        with patch.object(orch, "listed", lambda: looks.append(1) or listed()):
            lines = self.project("acme")
        self.assertEqual(looks, [1])
        self.assertEqual(lines, [
            "filed fix-api under acme", "in flight on acme, plan around it:",
            "  design", "    changing: f0.py, f1.py, f2.py, f3.py"])

    def test_anonymous_run_keeps_a_similarly_named_seats_plan_separate(self):
        config.save_session(self.cfg, "run-r1", "fable", ["opus"],
                            {"cwd": str(config.CODE), "repo": str(self.acme)})
        line = self.line("seat only", self.acme)
        config.plan_path("run-r1").write_text(line)
        self.add_run("r1", None, self.acme, "app.py")
        self.assertEqual(orch.in_flight("fix-api", self.acme), [
            ("run r1", [], {"app.py"}),
            ("run-r1", [line[6:].strip()], set()),
        ])


if __name__ == "__main__":
    unittest.main(verbosity=2)
