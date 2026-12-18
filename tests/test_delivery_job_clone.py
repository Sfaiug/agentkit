"""A queued job follows its local clone through worktree changes."""

from contextlib import chdir
import os
import shutil
import unittest
from unittest.mock import patch

from test_delivery_job_destination import JobDestinationFixture
from agentkit import config, job, local_clone, record, run, staffing


class JobClone(JobDestinationFixture):
    def test_inherited_git_directories_cannot_choose_an_implicit_checkout(self):
        other = self.other / ".git"
        with chdir(self.repo), patch.dict(os.environ, GIT_DIR=str(other), GIT_COMMON_DIR=str(other),
                                         GIT_WORK_TREE=str(self.other)):
            with self.assertRaises(config.Error):
                self.queue(None)
        self.assertFalse((other / local_clone.MARK).exists())
        self.assertEqual(job.job_dirs(), [])

    def test_inherited_worktree_distinguishes_a_bare_repo_from_scratch(self):
        bare = self.root / "acme.git"
        self.git(self.root, "clone", "-q", "--bare", self.repo, bare)
        plain = self.root / "plain"
        plain.mkdir()
        with patch.dict(os.environ, GIT_WORK_TREE=str(self.repo), GIT_CEILING_DIRECTORIES=str(self.root)):
            with chdir(bare), self.assertRaises(config.Error):
                self.queue(None)
            self.assertEqual(job.job_dirs(), [])
            with chdir(plain):
                self.queue(None)
                _, state = self.start()
            self.assertTrue(state["scratch"])
        self.assertFalse((self.repo / ".git" / local_clone.MARK).exists())

    def test_an_appearing_project_cannot_authorize_an_unrelated_clone(self):
        other = self.other / ".git"
        with chdir(self.repo), patch.dict(os.environ, GIT_DIR=str(other), GIT_WORK_TREE=str(self.other)), \
                patch.object(run, "task_project", side_effect=[None, self.repo]):
            with self.assertRaises(config.Error):
                self.queue(None)
            self.queue(None)
        self.assertEqual(self.step["repo"], str(self.repo))
        self.assertFalse((other / local_clone.MARK).exists())

    def test_replacement_during_admission_blocks_the_next_fetch_or_allocation(self):
        checkout = self.root / "current"
        self.git(self.root, "clone", "-q", self.repo, checkout)

        def replace(path):
            shutil.rmtree(path)
            self.git(self.root, "clone", "-q", self.repo, path)
            return 0, ""

        for ordered in (True, False):
            with self.subTest(ordered=ordered):
                self.queue(checkout, ordered=ordered)
                with patch.object(run, "require_project_contract", side_effect=replace), \
                        patch.object(run, "fetch_branches", side_effect=AssertionError("fetched")), \
                        self.assertRaises(job.RefusedTask):
                    self.start()
        self.queue(checkout, ordered=True)
        with patch.object(run, "fetch_branches", side_effect=replace) as fetch, \
                self.assertRaises(job.RefusedTask):
            self.start()
        fetch.assert_called_once_with(checkout)
        self.assertEqual(record.run_dirs(), [])

    def test_same_origin_reclone_blocks_before_models_fetch_or_run(self):
        checkout = self.root / "current"
        self.git(self.root, "clone", "-q", self.repo, checkout)
        overrides = {"GIT_DIR": str(self.repo / ".git"), "GIT_COMMON_DIR": str(self.repo / ".git"),
                     "GIT_WORK_TREE": str(self.repo)}
        with patch.dict(os.environ, overrides):
            self.queue(checkout, ordered=True)
            self.assertEqual(job.job_checkout(self.step), checkout)
        self.assertFalse((self.repo / ".git" / local_clone.MARK).exists())
        shutil.rmtree(checkout)
        self.git(self.root, "clone", "-q", self.repo, checkout)
        with patch.dict(os.environ, overrides), \
                patch.object(run, "fetch_branches", side_effect=AssertionError("fetched")), \
                patch.object(staffing, "collect_usage", side_effect=AssertionError("picked models")):
            with self.assertRaises(job.RefusedTask):
                self.start()
            self.assertEqual(job.run_job_loop(self.cfg, self.directory, self.saved), 1)
        step, = job.read_job(self.directory)["tasks"]
        self.assertEqual(step["state"], "blocked")
        self.assertIn(str(checkout), step["findings"])
        self.assertFalse((checkout / ".git" / local_clone.MARK).exists())
        self.assertEqual(record.run_dirs(), [])

    def test_another_mark_in_the_same_git_directory_is_refused(self):
        self.queue(self.other)
        other = self.other / ".git" / local_clone.MARK
        self.queue(self.repo)
        mark = self.repo / ".git" / local_clone.MARK
        mark.write_bytes(other.read_bytes())
        with self.assertRaises(job.RefusedTask):
            self.start()
        self.assertEqual(record.run_dirs(), [])

    def test_broken_git_directory_blocks_even_with_its_mark(self):
        self.queue(self.repo)
        (self.repo / ".git" / "HEAD").unlink()
        with self.assertRaises(job.RefusedTask):
            self.start()
        self.assertEqual(record.run_dirs(), [])

    def test_an_invalid_mark_is_never_repaired(self):
        self.queue(self.repo)
        mark = self.repo / ".git" / local_clone.MARK
        mark.write_bytes(b"\xff")
        with self.assertRaises(job.RefusedTask):
            self.start()
        with self.assertRaises(config.Error):
            self.queue(self.repo)
        self.assertEqual(mark.read_bytes(), b"\xff")
        self.assertEqual(record.run_dirs(), [])

    def test_a_directory_in_place_of_the_mark_leaves_no_open_descriptor(self):
        self.queue(self.repo)
        mark = self.repo / ".git" / local_clone.MARK
        mark.unlink()
        mark.mkdir()
        before = len(os.listdir("/proc/self/fd"))
        with self.assertRaises(job.RefusedTask):
            self.start()
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_refreshed_worktree_on_a_new_branch_and_commit_keeps_its_clone(self):
        path = self.root / "linked"
        self.git(self.repo, "worktree", "add", "-q", "--detach", path)
        self.queue(path)
        self.git(self.repo, "worktree", "remove", path)
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", "Next")
        self.git(self.repo, "worktree", "add", "-q", "-b", "next", path)
        _, state = self.start()
        self.assertEqual(state["repo"], str(path))

    def test_old_step_with_only_a_path_still_starts_without_a_mark(self):
        self.queue(self.repo)
        del self.step["clone_id"]
        mark = self.repo / ".git" / local_clone.MARK
        mark.unlink()
        _, state = self.start()
        self.assertEqual(state["repo"], str(self.repo))
        self.assertFalse(mark.exists())

    def test_old_implicit_step_keeps_its_inherited_checkout(self):
        self.queue(self.repo)
        del self.step["clone_id"]
        self.write(None)
        with chdir(self.root), patch.dict(os.environ, GIT_DIR=str(self.repo / ".git"),
                                         GIT_WORK_TREE=str(self.repo)):
            _, state = self.start()
        self.assertEqual(state["repo"], str(self.repo))


if __name__ == "__main__":
    unittest.main(verbosity=2)
