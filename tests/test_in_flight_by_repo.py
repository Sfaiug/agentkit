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
from agentkit import config, gitcall, history, orch, plan, status
from agentkit import record as run_record

TASK = "---\nfiles: {}\n---\n# t\n"


class InFlightByRepo(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {config.SESSION_ENV: "fix-api",
                                                         "LC_ALL": "C.UTF-8"}))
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

    def finish_task(self, repo, rounds=2):
        history.start_run(repo.name, repo=str(repo), kind="task", started_at=100,
                          task_words=450, task_points=4)
        history.finish_run(repo.name, final_state="pass", rounds_used=rounds, finished_at=150,
                           rules_bytes=2100)

    def project(self, checkout="acme", encoding="utf-8"):
        with io.TextIOWrapper(io.BytesIO(), encoding=encoding) as out, redirect_stdout(out):
            self.assertEqual(orch.main(["project", checkout]), 0)
            out.seek(0)
            return out.read().splitlines()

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

    def test_project_shows_its_own_sizing_history(self):
        self.finish_task(self.acme)
        self.finish_task(self.bramble, 4)
        for columns, cap in ((60, 60), (250, 120)):
            with self.subTest(columns=columns), patch.dict(os.environ, {"COLUMNS": str(columns)}):
                lines = self.project(str(self.acme))
                self.assertLessEqual(max(map(len, lines)), cap)
                self.assertEqual(" ".join(lines[1:-1]), status.size_summary_line("acme"))
                self.assertEqual(lines[-1], "nothing else in flight on acme")

    def test_linked_checkout_uses_its_old_history_until_the_target_has_its_own(self):
        self.finish_task(self.acme, 4)
        target = self.acme.rename(self.root / "acme-server")
        self.acme.symlink_to(target, target_is_directory=True)
        self.assertIn("acme: last 20 tasks: median 4 rounds", " ".join(self.project()))
        self.finish_task(target)
        self.assertEqual(" ".join(self.project()[1:-1]), status.size_summary_line(target.name))
        self.assertEqual(config.load_session(self.cfg, "fix-api")["repo"], str(self.acme))

    def test_worktree_supplies_history_only_when_the_main_checkout_has_none(self):
        tree = config.WT / "acme-api"
        gitcall.git(self.acme, "init", "-q")
        gitcall.git(self.acme, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        gitcall.git(self.acme, "worktree", "add", "-q", "--detach", str(tree))
        (self.root / "api").symlink_to(tree, target_is_directory=True)
        self.finish_task(tree)
        summary = status.size_summary_line(tree.name)
        self.assertEqual(" ".join(self.project("~/api")[1:-1]), summary)
        self.ended(tree.name, project=str(self.acme), repo=str(tree))
        self.assertEqual(self.project("bramble")[1:-1], [])
        moved = self.root / "acme-rest"
        gitcall.git(self.acme, "worktree", "move", str(tree), str(moved))
        tree.symlink_to(moved, target_is_directory=True)
        for checkout in ("acme", str(self.acme), str(tree)):
            with self.subTest(checkout=checkout), parses() as reads:
                self.assertEqual(" ".join(self.project(checkout)[1:-1]), summary)
                self.assertEqual(reads.count(tree.name), 1)
        self.assertEqual(config.load_session(self.cfg, "fix-api")["repo"], str(self.acme))
        self.finish_task(self.acme, 4)
        self.assertEqual(" ".join(self.project(str(tree))[1:-1]), status.size_summary_line("acme"))

    def test_ascii_output_keeps_the_summary_and_queued_work(self):
        self.finish_task(self.acme)
        history.update_run("acme", task_words=100, task_points=1)
        self.add_run("r1", None, self.acme, "api.py")
        lines = self.project(encoding="ascii")
        self.assertIn("median 2 rounds, over 400 words: -, over 3 points: -, AGENTS.md",
                      " ".join(lines))
        self.assertIn("    changing: api.py", lines)
        self.assertTrue(config.load_session(self.cfg, "fix-api")["filed"])

    def test_unreadable_adapter_settings_do_not_hide_queued_work(self):
        self.finish_task(self.acme)
        self.add_run("r1", None, self.acme, "api.py")
        (self.root / "extra.toml").write_text("[instructions\n")
        for path in ("~acmebuild/adapters", str(self.root)):
            with self.subTest(path=path), patch.dict(os.environ, {config.ADAPTER_DIR_ENV: path}), \
                    patch("pwd.getpwnam", side_effect=KeyError):
                self.assertIn("    changing: api.py", self.project())
                self.assertTrue(config.load_session(self.cfg, "fix-api")["filed"])

    def test_a_run_launched_from_no_seat_is_listed_by_its_id(self):
        self.add_run("r1", None, self.acme, "app.py")
        self.assertEqual(self.project(), [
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
        with patch.object(orch, "listed", lambda: looks.append(1) or listed()):
            lines = self.project()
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
