"""A project's cleanup may leave a different checkout at the path being removed."""

from contextlib import nullcontext, redirect_stdout
import io
from itertools import count
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import browser, config, gc, gitcall, handback, orch, retention, run, stop, worktrees  # noqa: E402

NAME = "20261219-0900-fix-api"
SWITCH = "git switch -qc ak/acme-other && echo new > note"
REPLACE = 'mv "$PWD" "$HOME/old" && cp -a "$HOME/old" "$PWD" && echo new > "$PWD/note"'


class CleanupExclusive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="cleanup-"))).resolve()
        self.enterContext(patch.object(config, "HOME", self.root / ".agentkit"))
        self.enterContext(patch.object(config, "CODE", self.root / "code"))
        self.enterContext(patch.object(retention, "process_dirs", return_value=[]))
        self.enterContext(patch.object(orch, "user_manager", return_value=False))
        self.enterContext(patch.object(gc, "TMP_BASE", self.root / "tmp"))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AK_NOTIFY_SINK": "dry-run",
            "AK_HOST_READINGS": '{"cpus": 8, "free_mb": 20000, "load": 0}',
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "EMAIL": "cleanup@localhost",
            "GIT_AUTHOR_NAME": "Cleanup test", "GIT_COMMITTER_NAME": "Cleanup test"}, clear=True))
        config.ensure_dirs()
        self.repo = self.root / "acme"
        self.git("init", "-q", "-b", "main", self.repo, at=self.root)
        (self.repo / "AGENTS.md").write_text('---\ncleanup: sh "$HOME/during"\n---\n# acme\n')
        self.git("add", "AGENTS.md")
        self.git("commit", "-q", "-m", "base")
        self.wt, self.run_dir = config.WT / NAME, config.RUNS / NAME
        self.git("worktree", "add", "-q", str(self.wt), "-b", f"ak/{NAME}")
        self.run_dir.mkdir()
        self.state = {"run_id": NAME, "repo": str(self.repo), "worktree": str(self.wt),
                      "branch": f"ak/{NAME}", "state": "pass", "merged": True,
                      "pid": 2147483647, "finished_at": 1000.0, "launched_session": None}
        (self.run_dir / "run.json").write_text(json.dumps(self.state))
        self.told = []

    def git(self, *args, at=None):
        return subprocess.run(["git", "-C", str(at or self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def drop(self, command, remove=None):
        (self.root / "during").write_text(command)
        if remove:
            return remove()
        return worktrees.drop_checkout(self.state, self.told.append)

    def assert_left(self, branch):
        self.assertEqual((self.wt / "note").read_text(), "new\n")
        self.assertEqual(self.git("branch", "--show-current", at=self.wt), branch)
        self.assertTrue(self.git("branch", "--list", self.state["branch"]))
        self.assertNotIn("branch_removed", self.state)
        self.assertTrue(any(f"left worktree {self.wt}" in line for line in self.told), self.told)

    def test_a_switch_in_place_keeps_both_branches(self):
        with patch.dict(os.environ, GIT_DIR=str(self.repo / ".git")):
            self.assertIsNone(self.drop("unset GIT_DIR; " + SWITCH))
        self.assert_left("ak/acme-other")

    def test_the_same_branch_name_in_another_repository_stays(self):
        self.git("clone", "-q", self.repo, self.root / "other")
        self.assertIsNone(self.drop('rm .git AGENTS.md && git -C "$HOME/other" worktree add '
                                    f'-q -b {self.state["branch"]} "$PWD" && echo new > note'))
        self.assert_left(self.state["branch"])

    def test_a_new_directory_on_the_same_branch_stays_even_from_the_sweep(self):
        with patch.object(gc, "unremovable", return_value=True):
            self.assertEqual(self.drop(REPLACE, lambda: gc.sweep(self.told.append)), [])
        self.assert_left(self.state["branch"])

    def test_a_collector_cannot_clear_the_switched_checkout_by_hand(self):
        with patch.object(gc, "unremovable", return_value=True):
            self.assertIsNone(self.drop(SWITCH, lambda: gc.drop_tree(self.state, self.wt, self.told.append)))
        self.assert_left("ak/acme-other")

    def test_a_failed_warning_does_not_send_the_replacement_to_the_fallback(self):
        def report(_message):
            raise OSError("collector log unavailable")

        with patch.object(gc, "unremovable", return_value=True):
            self.assertIsNone(self.drop(REPLACE, lambda: gc.drop_tree(self.state, self.wt, report)))
        self.assertEqual((self.wt / "note").read_text(), "new\n")

    def test_the_same_gc_cannot_take_the_sweeps_replacement_with_the_old_run(self):
        (self.root / "during").write_text(REPLACE)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(gc.cmd_gc([]), 0)
        self.told = out.getvalue().splitlines()
        self.assertNotIn("gc: no eligible artifacts", self.told)
        self.assertTrue((self.run_dir / "run.json").exists(), self.told)
        self.assert_left(self.state["branch"])

    def test_whole_run_refusal_holds_when_the_unmerged_tree_comes_up_again(self):
        self.state.update(merged=False, no_merge=True)
        (self.run_dir / "run.json").write_text(json.dumps(self.state))
        with patch.object(gc, "unremovable", return_value=True):
            self.assertEqual(self.drop(REPLACE, lambda: gc.gc(self.told.append)), [])
        self.assertTrue((self.run_dir / "run.json").exists())
        self.assert_left(self.state["branch"])

    def fail_reads(self, *reads, code=None):
        call, number = gitcall.run_capped, count(1)

        def failed(cmd, **kw):
            if "--show-current" in cmd and next(number) in reads:
                if code is None:
                    raise subprocess.TimeoutExpired(cmd, kw["timeout"])
                return subprocess.CompletedProcess(cmd, code, b"", b"checkout unavailable")
            return call(cmd, **kw)

        return patch.object(gitcall, "run_capped", side_effect=failed)

    def test_a_failed_branch_read_cannot_pass_as_detached(self):
        with self.fail_reads(1, 2, code=1):
            self.assertIsNone(self.drop(SWITCH))
        self.assert_left("ak/acme-other")

    def test_an_unknown_start_is_no_proof_even_on_the_same_branch(self):
        with self.fail_reads(1):
            self.assertIsNone(self.drop("echo new > note"))
        self.assert_left(self.state["branch"])
        # A separate removal has no cleanup left to run.
        self.assertTrue(worktrees.drop_checkout(self.state))
        self.assertFalse(self.wt.exists())

    def test_two_timeouts_do_not_establish_that_the_same_checkout_is_there(self):
        with self.fail_reads(1, 2), patch.object(gc, "unremovable", return_value=True):
            self.assertEqual(self.drop(REPLACE, lambda: gc.sweep(self.told.append)), [])
        self.assert_left(self.state["branch"])

    def test_two_timeouts_cannot_hide_a_switch_in_the_same_directory(self):
        with self.fail_reads(1, 2):
            self.assertIsNone(self.drop(SWITCH))
        self.assert_left("ak/acme-other")

    def test_an_unknown_end_keeps_the_tree(self):
        with self.fail_reads(2):
            self.assertIsNone(self.drop("echo new > note"))
        self.assert_left(self.state["branch"])

    def test_a_traced_detached_checkout_still_goes(self):
        self.git("switch", "--detach", at=self.wt)
        with patch.dict(os.environ, GIT_TRACE="1"):
            self.assertTrue(self.drop("true"))
        self.assertFalse(self.wt.exists())

    def test_seat_release_cannot_retry_a_refusal_or_offer_the_renamed_branch(self):
        self.state.update(state="running", launched_session="acme")
        (self.run_dir / "run.json").write_text(json.dumps(self.state))
        (self.root / "during").write_text("git branch -m ak/acme-other && echo new > note")
        with (patch.object(stop, "marker_pids", return_value=[]), patch.object(handback, "redress_seat"),
              patch.object(browser, "close_owned"), redirect_stdout(io.StringIO()) as out):
            stop.release_session("acme")
        self.assertEqual((self.wt / "note").read_text(), "new\n")
        self.assertIn(f"branch {self.state['branch']} removal unconfirmed", out.getvalue())
        self.assertFalse(json.loads((self.run_dir / "run.json").read_text())["stop_kept"])

    def test_a_run_ending_cannot_retry_its_own_refusal(self):
        self.state.update(state="not_needed", merged=False, not_needed="already delivered",
                          repair=True, launched_session="acme")
        (self.run_dir / "run.json").write_text(json.dumps(self.state))
        (self.root / "during").write_text(REPLACE)
        for name in ("settle_delivered_line", "start_followups", "redress_seat",
                     "history_finish", "stop_run_tree", "started_on"):
            self.enterContext(patch.object(run, name))
        with (patch.object(browser, "close_owned"), patch.object(run, "run_slot", return_value=nullcontext()),
              patch.object(run.history, "sample_rss", return_value=None),
              patch.object(run.history, "close_step"), patch.object(run.history, "Sampler")):
            self.assertEqual(run.drive({}, self.run_dir, None, self.told.append, job=lambda: self.state), 0)
        self.assert_left(self.state["branch"])
        self.assertTrue(worktrees.drop_checkout(self.state, keep_branch=False))

    def test_the_same_checkout_with_a_linked_git_directory_goes_with_its_branch(self):
        (self.wt / ".git").unlink()
        (self.wt / ".git").symlink_to(self.repo / ".git" / "worktrees" / NAME)
        self.assertTrue(self.drop('echo done > "$HOME/cleaned"'))
        self.assertTrue((self.root / "cleaned").exists())
        self.assertFalse(self.wt.exists())
        self.assertFalse(self.git("branch", "--list", self.state["branch"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
