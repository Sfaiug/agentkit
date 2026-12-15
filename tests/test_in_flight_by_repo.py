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
from fixtures.sandbox import Sandbox, parses
from agentkit import config, gitcall, history, orch, plan, waiter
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

    def report(self, checkout):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", str(checkout)]), 0)
        self.assertEqual(config.session_record("fix-api")["repo"], str(self.acme))
        return " ".join(out.getvalue().split())

    def worktree(self, name):
        gitcall.git(self.acme, "init", "-q")
        gitcall.git(self.acme, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        tree = config.WT / name
        gitcall.git(self.acme, "worktree", "add", "-q", "--detach", str(tree))
        return tree

    def finish(self, key, repo, rounds, project=None, **fields):
        history.start_run(key, repo=str(repo), kind="task", started_at=100, task_words=450)
        history.finish_run(key, final_state="pass", rounds_used=rounds, finished_at=150, **fields)
        if project:
            directory = config.RUNS / key
            directory.mkdir()
            run_record.save_state(directory, {"repo": str(repo), "project": str(project),
                                              "state": "pass"})

    def test_project_shows_its_own_sizing_history(self):
        tree = self.worktree("bramble")
        self.finish("main", self.acme, 2)
        self.finish("other", self.bramble, 4, rules_bytes=500)
        text = self.report(tree)
        self.assertIn("acme: last 20 tasks: median 2 rounds", text)
        self.assertNotIn("bramble: last 20 tasks", text)
        self.assertIn("nothing else in flight on acme", text)

        self.finish("linked", tree, 1, project=self.acme)
        text = self.report(tree)
        self.assertIn("acme: last 20 tasks: median 2 rounds", text)
        self.assertIn("bramble: last 20 tasks: median 1 rounds", text)
        self.assertNotIn("AGENTS.md 500 bytes", text)

    def test_project_finds_a_worktrees_sample_and_keeps_history_across_moves(self):
        tree = self.worktree("acme-api")
        self.finish("linked", tree, 2, project=self.acme)
        for checkout in (tree, self.acme, "acme"):
            with parses() as reads:
                self.assertIn("acme-api: last 20 tasks: median 2 rounds", self.report(checkout))
            self.assertEqual(reads, ["linked"])
        moved = self.root / "api-moved"
        gitcall.git(self.acme, "worktree", "move", str(tree), str(moved))
        tree.symlink_to(moved)
        self.assertIn("acme-api: last 20 tasks: median 2 rounds", self.report(tree))

        self.finish("main", self.acme, 3)
        self.acme.symlink_to(self.acme.rename(self.root / "acme-moved"))
        for checkout in (self.acme, "acme"):
            self.assertIn("acme: last 20 tasks: median 3 rounds", self.report(checkout))

    def test_project_uses_resolved_history_without_losing_in_flight_on_read_error(self):
        target = Path.home() / "backend"
        self.acme.rename(target)
        self.acme.symlink_to(target)
        self.add_run("r1", "design", self.acme, "routes.py")
        self.finish("r2", target, 2)
        writing = waiter.writing

        def without_wait(database, wait=True):
            self.assertFalse(wait, "a sizing read must not wait for the writer")
            return writing(database, wait=wait)

        with writing(history.path()), patch.object(waiter, "writing", without_wait):
            text = self.report("acme")
        self.assertLess(text.index("changing: routes.py"), text.index("backend: last 20 tasks"))
        with patch.object(history, "size_summary", side_effect=OSError):
            self.assertIn("changing: routes.py", self.report("acme"))

    def test_a_run_launched_from_no_seat_is_listed_by_its_id(self):
        self.add_run("r1", None, self.acme, "app.py")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", "acme"]), 0)
        self.assertEqual(out.getvalue().splitlines(), [
            "filed fix-api under acme",
            "in flight on acme, plan around it:",
            "  run r1",
            "    changing: app.py",
        ])

    def test_one_look_at_the_checkouts_files_every_seat_and_run(self):
        # a look for each, asking git about every checkout there, took 18 s on a host with 50
        # seats and 5,000 runs
        for n in range(4):
            self.add_run(f"r{n}", "design", self.acme, f"f{n}.py")
        looks, listed = [], orch.listed
        with patch.object(orch, "listed", lambda: looks.append(1) or listed()), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(orch.main(["project", "acme"]), 0)
        self.assertEqual(looks, [1])
        self.assertEqual(out.getvalue().splitlines(), [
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
