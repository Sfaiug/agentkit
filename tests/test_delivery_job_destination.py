"""A job keeps each step's checkout, while its goal can still change before launch."""

from contextlib import chdir, redirect_stdout
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import config, job, record, run, staffing, turns


class JobDestinationFixture(LiveRuns):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: "", "AK_MAX_RUNS": "0", "AK_RUN_DEPTH": "0"}))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.cfg = config.load()
        self.other = self.root / "other"
        self.git(self.root, "clone", "-q", self.repo, self.other)
        for repo, rounds in ((self.repo, 2), (self.other, 4)):
            (repo / "AGENTS.md").write_text(
                f"---\ntests: none\nhealth: none\nreview_rounds: {rounds}\n---\n")
            self.git(repo, "add", "AGENTS.md")
            self.git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                     "commit", "-qm", "Rules")
            self.git(repo, "update-ref", config.RULES_REF, "HEAD")
        self.path = self.root / "fix-api.md"

    def write(self, repo, goal="Fix API"):
        front = f"---\nrepo: {repo}\n---\n" if repo else ""
        self.path.write_text(f"{front}# Fix API\n\n## Goal\n{goal}\n\n## Done when\n```bash\ntrue\n```\n")

    def queue(self, repo, ordered=False):
        self.write(repo)
        self.directory, _ = job.job_create(self.cfg, [self.path], {"--in-order": ordered}, None)
        self.saved = job.read_job(self.directory)
        self.step = self.saved["tasks"][0]

    def start(self):
        directory, _ = job.job_start_task(self.cfg, self.directory, self.step, self.saved["opts"],
                                          lambda _: None)
        return directory, record.read_state(directory)


class JobDestination(JobDestinationFixture):
    def test_worker_checks_destination_after_slot(self):
        checkout = self.root / "current"
        self.git(self.root, "clone", "-q", self.repo, checkout)
        self.git(checkout, "update-ref", config.RULES_REF, "HEAD")
        self.queue(checkout)
        directory, receipt = self.start()

        def pickup():
            run.loop(self.cfg, directory, directory / "task.md", receipt["launch_opts"], self.logs.append)

        with patch.object(run.gitcall, "no_auto_gc", side_effect=StopIteration) as setup, \
                patch.object(run, "fetch_branches", side_effect=AssertionError("fetched")):
            original = checkout.rename(self.root / "original")
            self.git(self.root, "clone", "-q", self.repo, checkout)
            with self.assertRaisesRegex(config.Error, "Restore the queued clone or start a new job"):
                pickup()

            checkout.rename(self.root / "replacement")
            original.rename(checkout)
            self.git(checkout, "remote", "set-url", "origin", self.other)
            with self.assertRaisesRegex(config.Error, "Start a new job to use this origin"):
                pickup()

            self.git(checkout, "remote", "set-url", "origin", self.repo)
            self.git(checkout, "checkout", "-qb", "next")
            with self.assertRaises(StopIteration):
                pickup()
            setup.assert_called_once_with(checkout)

    def test_destination_change_blocks_before_models_and_at_launch(self):
        for before, after in ((None, self.other), (self.repo, self.other),
                              (self.repo, "none"), ("none", self.repo)):
            with self.subTest(before=before, after=after):
                with chdir(self.repo):
                    self.queue(before)
                self.write(after)
                with self.assertRaises(job.RefusedTask):
                    self.start()
                # A finished repo line decides even while the checks are still being written.
                if "none" in (before, after):
                    self.path.write_text(self.path.read_text().partition("```")[0])
                    with self.assertRaises(job.RefusedTask):
                        self.start()
                with patch.object(staffing, "collect_usage", side_effect=AssertionError("picked models")):
                    self.assertEqual(job.run_job_loop(self.cfg, self.directory, self.saved), 1)
                step = job.read_job(self.directory)["tasks"][0]
                self.assertEqual(step["state"], "blocked")
                self.assertIn(str(self.repo), step["findings"])
                self.assertIn("scratch" if "none" in (before, after) else str(self.other), step["findings"])
                self.assertEqual(record.run_dirs(), [])

    def drive(self, cfg, directory, *_args, **_kw):
        with record.record(directory) as state:
            state["state"] = "not_needed"

    def test_an_incomplete_utf8_character_does_not_strand_the_next_step(self):
        alias = self.root / "current"
        alias.symlink_to(self.repo)
        self.write(alias)
        first = self.path.rename(self.root / "first.md")
        self.write("none")
        directory, saved = job.job_create(self.cfg, [first, self.path], {}, None)
        steps = job.read_job(directory)["tasks"]
        self.assertEqual([step["repo"] for step in steps], [str(self.repo), None])

        first.write_bytes(first.read_bytes().partition(b"## Goal\n")[0] + b"## Goal\nRetry caf\xc3")
        with patch.object(staffing, "collect_usage", return_value={}), \
                patch.object(staffing, "pick_models"), patch.object(job, "JOB_TICK", .01), \
                patch.object(job, "job_drive", side_effect=self.drive):
            self.assertEqual(job.run_job_loop(self.cfg, directory, saved), 1)
        bad, good = job.read_job(directory)["tasks"]
        self.assertEqual((bad["state"], bad["run_id"]), ("failed", None))
        self.assertEqual(good["state"], "passed")
        self.assertTrue(record.read_state(config.RUNS / good["run_id"])["scratch"])

    def test_an_incomplete_save_while_models_are_busy_can_finish(self):
        for mode in ("missing", "partial", "empty", "cycle"):
            with self.subTest(mode=mode):
                alias = self.root / mode
                alias.symlink_to(self.repo)
                self.queue(alias)
                if mode == "cycle":
                    alias.unlink()
                    alias.symlink_to(alias)
                elif mode == "missing":
                    self.path.unlink()
                else:
                    self.path.write_text("---\n" if mode == "partial" else "")

                def pick(*_args, **_kw):
                    if not self.step.get("budget_wait"):
                        if mode == "cycle":
                            alias.unlink()
                            alias.symlink_to(self.repo)
                        self.write(alias, "Retry twice")
                        raise turns.Exhausted("busy")

                with patch.object(staffing, "collect_usage", return_value={}), \
                        patch.object(staffing, "pick_models", side_effect=pick), \
                        patch.object(staffing, "pair_refusal", return_value=None), \
                        patch.object(job, "job_parked_pick", return_value=False), \
                        patch.object(job, "JOB_PICKER_INTERVAL", 0), patch.object(job, "JOB_TICK", .01), \
                        patch.object(job, "job_drive", side_effect=self.drive):
                    self.assertEqual(job.run_job_loop(self.cfg, self.directory, self.saved), 0)
                directory = config.RUNS / self.step["run_id"]
                self.assertEqual(record.read_state(directory)["repo"], str(self.repo))
                self.assertEqual((directory / "task.md").read_text(), self.path.read_text())

    def test_a_cycle_cannot_be_queued_or_launched(self):
        alias = self.root / "current"
        alias.symlink_to(alias)
        with self.assertRaises(config.Error):
            self.queue(alias)
        self.queue(self.repo)
        self.write(alias)
        with self.assertRaises(job.RefusedTask):
            self.start()
        self.assertEqual(record.run_dirs(), [])

    def test_ordered_fetch_cannot_redirect_the_checked_text_or_its_policy(self):
        alias = self.root / "current"
        alias.symlink_to(self.repo)
        self.queue(self.repo, ordered=True)
        self.write(alias, "Fix the retry")
        checked = self.path.read_text()

        def move(checkout):
            self.assertEqual(checkout, self.repo)
            alias.unlink()
            alias.symlink_to(self.other)
            self.write(self.other)
            return 0, ""

        with patch.object(run, "fetch_branches", side_effect=move):
            directory, state = self.start()
        self.assertEqual((directory / "task.md").read_text(), checked)
        self.assertEqual((state["repo"], state["scratch"]), (str(self.repo), False))
        self.assertEqual(state["policy"]["review_rounds"], 2)

    def test_old_step_without_a_destination_still_uses_the_current_file(self):
        self.queue("none")
        del self.step["repo"]
        self.write(self.other)
        _, state = self.start()
        self.assertEqual(state["repo"], str(self.other))


if __name__ == "__main__":
    unittest.main(verbosity=2)
