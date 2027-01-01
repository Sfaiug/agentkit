"""A stop without `--keep` says its run's branch removed only once git deleted it.

Until the stop taking the branch records git's deletion -- that stop still cleaning up, a branch
its lookup did not find, a repo git cannot read -- a stop reads the removal unconfirmed.

Offline: a throwaway HOME, dead pids, and a real throwaway git repo whose run checkouts the
stops take; processes, tabs and seats are injected.
"""

from contextlib import redirect_stdout
import io
import os
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import browser, config, handback, job as jobs, orch, record, run, stop, worktrees

UNCONFIRMED = "stopped fix: branch ak/fix removal unconfirmed\n"
KEPT = "stopped fix: branch ak/fix kept; relaunch with from: ak/fix\n"


class BranchConfirmation(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.stack.enter_context(patch.object(stop, "marker_pids", return_value=[]))
        self.stack.enter_context(patch.object(handback, "redress_seat"))
        self.stack.enter_context(patch.object(browser, "close_owned"))
        self.repo = self.root / "acme"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        (self.repo / "tracked").write_text("base\n")
        self.git("add", ".")
        self.git("-c", "user.name=acme", "-c", "user.email=acme@localhost", "commit", "-qm", "base")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def branch_exists(self, branch):
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "--quiet",
                               f"refs/heads/{branch}"], capture_output=True).returncode == 0

    def running(self, name, **extra):
        wt = config.WT / name
        self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{name}")
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        record.save_state(directory, {
            "run_id": name, "title": name, "state": "running", "repo": str(self.repo),
            "worktree": str(wt), "branch": f"ak/{name}", "base": "main",
            "started_at": time.time() - 60, "pid": 999999999, "process_identity": None, **extra})
        return directory

    def job(self, name, run_id):
        (config.JOBS / name).mkdir(parents=True)
        jobs.save_job(config.JOBS / name, {"job_id": name, "finished_at": None, "tasks": [
            {"name": f"{run_id}.md", "state": "running", "run_id": run_id}]})

    def stop(self, run_id):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(stop.cmd_stop([run_id]), 0)
        return out.getvalue()

    def test_a_stop_during_the_cleanup_waits_for_gits_deletion_that_every_stop_then_reports(self):
        directory = self.running("fix", launched_session="acme-api")

        def cleanup(*_args):
            self.assertEqual(self.stop("fix"), UNCONFIRMED)
            with record.record(directory) as current:
                current["note"] = "written meanwhile"

        with patch.object(worktrees, "run_repo_cleanup", side_effect=cleanup) as during:
            self.assertEqual(self.stop("fix"), "stopped fix: branch ak/fix removed\n")
        during.assert_called_once()
        self.assertFalse(self.branch_exists("ak/fix"))
        state = record.read_state(directory)
        self.assertEqual((state["branch_removed"], state["note"]), ("ak/fix", "written meanwhile"))
        stop.release_session("acme-api")
        self.assertEqual(self.stop("fix"), "stopped fix: branch ak/fix removed\n")

    def test_a_job_stop_reports_its_runs_branch_removed_once_git_deleted_it(self):
        self.running("fix", job_id="batch")
        self.job("batch", "fix")

        def cleanup(*_args):
            self.assertEqual(self.stop("fix"), UNCONFIRMED)

        with patch.object(worktrees, "run_repo_cleanup", side_effect=cleanup) as during:
            self.assertEqual(self.stop("batch"), "stopped fix: branch ak/fix removed\nstopped batch\n")
        during.assert_called_once()
        self.assertEqual(self.stop("fix"), "stopped fix: branch ak/fix removed\n")

    def test_a_branch_already_gone_is_not_deleted_again_and_reads_unconfirmed(self):
        self.running("fix")
        self.git("worktree", "remove", str(config.WT / "fix"))
        self.git("branch", "-D", "ak/fix")
        with patch.object(run, "git_out", wraps=run.git_out) as calls:
            self.assertEqual(self.stop("fix"), UNCONFIRMED)
        self.assertNotIn("branch", [call.args[1] for call in calls.call_args_list])
        self.assertEqual(self.stop("fix"), UNCONFIRMED)

    def test_a_legacy_release_mark_leaves_removal_unconfirmed(self):
        self.ended("old", state="stopped", stop_kept=False, branch="ak/old", branch_removed=True)
        self.assertEqual(self.stop("old"), "stopped old: branch ak/old removal unconfirmed\n")

    def test_a_kept_branch_its_seats_release_deleted_is_no_longer_named_to_relaunch_from(self):
        self.running("fix", launched_session="acme-api")
        with redirect_stdout(io.StringIO()) as out:
            stop.cmd_stop(["fix", "--keep"])
        self.assertEqual(out.getvalue(), KEPT)
        stop.release_session("acme-api")
        self.assertFalse(self.branch_exists("ak/fix"))
        self.assertEqual(self.stop("fix"), UNCONFIRMED)
        with self.assertRaisesRegex(config.Error, f"^stopped runs are not resumed; {UNCONFIRMED.strip()}$"):
            run.cmd_resume(["fix"])

    def test_release_retries_unconfirmed_branches_of_registered_and_unregistered_checkouts(self):
        runs = [self.running(name, launched_session="acme-api", state="error", finished_at=1,
                             delivery_sha=self.git("rev-parse", "HEAD")) for name in ("fix", "api")]
        shutil.rmtree(self.repo / ".git/worktrees/api")
        with patch.object(run, "git", return_value=""):
            stop.release_session("acme-api")
        browser.close_owned.assert_called_once_with(session="acme-api", runs=["api", "fix"])
        for directory in runs:
            self.assertFalse((config.WT / directory.name).exists())
            self.assertTrue(self.branch_exists("ak/" + directory.name))
            self.assertNotIn("branch_removed", record.read_state(directory))

        stop.release_session("acme-api")
        for directory in runs:
            self.assertFalse(self.branch_exists("ak/" + directory.name))
            self.assertIs(record.read_state(directory)["branch_removed"], True)

    def test_release_only_marks_the_receipt_that_owned_the_deleted_branch(self):
        changes = {
            "branch": {"branch": "ak/other"},
            "retry": {"finished_at": 2},
            "owner": {"launched_session": "acme-ui"},
            "missing": None,
            "note": {"note": "written meanwhile"},
        }
        for name in changes:
            self.running(name, launched_session="acme-api", state="fail", finished_at=1)
        drop = worktrees.drop_checkout

        def drop_then_change(state, *args, run_dir, **kw):
            self.assertTrue(drop(state, *args, run_dir=run_dir, **kw))
            change = changes[run_dir.name]
            if change is None:
                (run_dir / "run.json").unlink()
            else:
                with record.record(run_dir) as current:
                    current.update(change)
            return True

        with patch.object(worktrees, "drop_checkout", drop_then_change):
            stop.release_session("acme-api")
        for name in changes:
            self.assertFalse(self.branch_exists("ak/" + name))
        for name in ("branch", "retry", "owner"):
            self.assertNotIn("branch_removed", record.read_state(config.RUNS / name))
        self.assertFalse((config.RUNS / "missing/run.json").exists())
        state = record.read_state(config.RUNS / "note")
        self.assertEqual(state["note"], "written meanwhile")
        self.assertIs(state["branch_removed"], True)

    def test_a_moved_repository_keeps_the_checkouts_until_release_can_retry(self):
        self.offline_release(plain=False)

    def test_a_plain_directory_keeps_the_checkouts_until_release_can_retry(self):
        self.offline_release(plain=True)

    def offline_release(self, plain):
        self.running("fix", launched_session="acme-api")
        self.running("api", launched_session="acme-api", job_id="batch", state="error",
                     finished_at=time.time() - 30)
        self.job("batch", "api")
        paths = [config.WT / name for name in ("fix", "api")]
        for wt in paths:
            self.git("worktree", "lock", str(wt))
            (wt / "draft").write_text("only copy")
        moved = self.repo.rename(self.root / "moved")
        if plain:
            self.repo.mkdir()
        self.assertEqual(self.stop("fix"), UNCONFIRMED)
        stop.release_session("acme-api")
        for wt in paths:
            self.assertNotIn("branch_removed", record.read_state(config.RUNS / wt.name))
        self.assertEqual(self.stop("fix"), UNCONFIRMED)
        self.assertEqual(self.stop("batch"),
                         "stopped api: branch ak/api removal unconfirmed\nstopped batch\n")
        self.assertEqual(self.stop("api"), "stopped api: branch ak/api removal unconfirmed\n")
        if plain:
            self.repo.rmdir()
        moved.rename(self.repo)
        for wt in paths:
            self.assertEqual((wt / "draft").read_text(), "only copy")
            self.assertTrue(self.branch_exists("ak/" + wt.name))
            self.git("worktree", "unlock", str(wt))
        stop.release_session("acme-api")
        for wt in paths:
            self.assertFalse(wt.exists())
            self.assertFalse(self.branch_exists("ak/" + wt.name))

    def test_a_deletion_git_refuses_or_never_answers_keeps_the_branch(self):
        self.running("fix")
        self.git("checkout", "-q", "--ignore-other-worktrees", "ak/fix")
        self.assertEqual(self.stop("fix"), KEPT)
        self.assertEqual(self.stop("fix"), KEPT)
        self.running("api")
        with patch.object(run, "git", side_effect=run.Stopped("git timed out")):
            self.assertEqual(self.stop("api"),
                             "stopped api: branch ak/api kept; relaunch with from: ak/api\n")
        self.assertTrue(self.branch_exists("ak/fix") and self.branch_exists("ak/api"))
        self.assertTrue(record.read_state(config.RUNS / "api")["stop_kept"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
