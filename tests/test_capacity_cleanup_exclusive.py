"""A project's cleanup may leave a different checkout at the path being removed."""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
import io
from itertools import count
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentkit import (browser, config, gate, gc, gitcall, handback, orch, record, retention, run, stop,  # noqa: E402
                      watch, worktrees)

AK = Path(__file__).resolve().parents[1] / "bin" / "ak"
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

    def before_reads(self, act):
        """`act(path)` ahead of each record read, by a claim or by a plain look: each has its reader."""
        def ahead(read):
            def reading(path, **kw):
                act(path)
                return read(path, **kw)
            return reading

        return patch.multiple(record, _state=ahead(record._state), _read_regular=ahead(record._read_regular))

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

    def test_seat_release_takes_a_failed_run_unless_it_was_resumed_during_the_line(self):
        self.state.update(state="fail", verdict="FAIL", merged=False, launched_session="acme")
        resumed = self.root / "resumed.json"
        resumed.write_text(json.dumps({**self.state, "state": "queued", "pid": None,
                                       "finished_at": None, "slot_waiting": True}))
        for during, stays in ((f'cp "{resumed}" "{self.run_dir}/run.json"\necho new > note', True),
                              ("true", False)):
            with self.subTest(stays=stays):
                self.write()
                (self.run_dir / "cleanup.log").unlink(missing_ok=True)
                self.status_line(during)
                with (patch.object(stop, "marker_pids", return_value=[]),
                      patch.object(handback, "redress_seat"), patch.object(browser, "close_owned"),
                      redirect_stdout(io.StringIO())):
                    stop.release_session("acme")
                self.assert_line_ran(tree=stays)
                self.assertEqual(bool(self.branch()), stays)
                self.assertEqual("branch_removed" in record.read_state(self.run_dir), not stays)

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

    def test_a_merged_ending_removes_its_checkout_only_once(self):
        self.state.update(launched_session="acme", repair=True)
        self.write()
        (self.root / "during").write_text('echo done >> "$HOME/cleaned"')
        with (worktrees.removal_pass() as refused, patch.object(browser, "close_owned") as close,
              patch.object(worktrees, "drop_checkout", wraps=worktrees.drop_checkout) as drop,
              patch.object(gc, "retire_missing_checkout", wraps=gc.retire_missing_checkout) as retire):
            worktrees.settle_run(self.state, self.run_dir, self.told.append)
            self.assertFalse(self.wt.exists())
            self.assertFalse(self.branch())
            with worktrees.removal_pass():
                state = record.read_state(self.run_dir)
                worktrees.settle_run(state, self.run_dir, self.told.append)
                with record.recovery_lock(self.run_dir):
                    handback.announce(state, self.run_dir, self.told.append)
            latest = record.read_state(self.run_dir)
            self.assertTrue(latest["handed_back"])
            worktrees.settle_run(latest, self.run_dir, self.told.append)
            self.assertEqual(close.call_count, 3)
            drop.assert_called_once()
            retire.assert_not_called()
            self.assertFalse(refused, self.told)
        self.assertEqual((self.root / "cleaned").read_text(), "done\n")

    def test_an_empty_branch_lookup_leaves_the_merged_ending_to_retry(self):
        (self.root / "during").write_text("true")
        self.state["branch_removed"] = self.state["branch"]
        self.write()
        git = run.git
        lookup = ("rev-parse", "--verify", "--quiet", "refs/heads/" + self.state["branch"])

        def uncertain(repo, *args, **kw):
            if (repo == self.state["repo"] and args == lookup and kw.get("check") is False
                    and not self.wt.exists()):
                return ""
            return git(repo, *args, **kw)

        with worktrees.removal_pass() as refused, patch.object(browser, "close_owned"):
            with patch.object(run, "git", uncertain):
                worktrees.settle_run(self.state, self.run_dir, self.told.append)
            self.assertFalse(self.wt.exists())
            self.assertTrue(self.branch())
            self.assertFalse(refused, self.told)
            retry = record.read_state(self.run_dir)
            self.assertEqual(retry["branch_removed"], self.state["branch"])
            worktrees.settle_run(retry, self.run_dir, self.told.append)
            self.assertFalse(self.branch(), self.told)

    def test_a_failed_branch_drop_retries_and_a_later_pass_retires_an_interrupted_checkout(self):
        (self.root / "during").write_text("true")
        with self.assertRaisesRegex(KeyError, "acme"), worktrees.removal_pass():
            with patch.object(worktrees, "drop_local_branch", return_value=False):
                worktrees._drop_told(self.state, self.told.append, self.run_dir)
            self.assertFalse(self.wt.exists())
            self.assertTrue(self.branch())
            with record.recovery_lock(self.run_dir):
                worktrees._drop_told(self.state, self.told.append, self.run_dir)
                self.assertTrue(self.branch())
            self.assertFalse(self.branch(), self.told)
            raise KeyError("acme")

        self.git("worktree", "add", "-q", str(self.wt), "-b", self.state["branch"])
        shutil.rmtree(self.wt)
        with worktrees.removal_pass():
            worktrees._drop_told(record.read_state(self.run_dir), self.told.append, self.run_dir)
        self.assertFalse(self.branch(), self.told)
        self.assertFalse((self.repo / ".git" / "worktrees" / NAME).exists())

    def test_a_completed_ending_supersedes_a_pending_drop_without_skipping_the_new_attempt(self):
        (self.root / "during").write_text("true")
        with worktrees.removal_pass():
            worktrees._drop_told(self.state, self.told.append, self.run_dir)
            self.assertFalse(self.branch())
            previous = record.read_state(self.run_dir)
            self.state.update(finished_at=2000.0)
            self.write()
            self.git("branch", self.state["branch"])
            with record.recovery_lock(self.run_dir):
                worktrees._drop_told(self.state, self.told.append, self.run_dir)
                worktrees._drop_told(previous, self.told.append, self.run_dir)
            self.assertTrue(self.branch())
            worktrees._drop_told(self.state, self.told.append, self.run_dir)
            self.assertFalse(self.branch(), self.told)

    def test_a_linked_git_directory_keeps_the_checkout_until_its_pointer_is_restored(self):
        dot = self.wt / ".git"
        pointer = dot.read_bytes()
        dot.unlink()
        dot.symlink_to(self.repo / ".git" / "worktrees" / NAME)
        self.assertIsNone(self.drop('echo done >> "$HOME/cleaned"'))
        self.assertTrue(dot.is_symlink())
        self.assertTrue((self.wt / "AGENTS.md").is_file())
        self.assertTrue(self.branch())
        self.assertNotIn("branch_removed", self.state)
        dot.unlink()
        dot.write_bytes(pointer)
        self.assertTrue(worktrees.drop_checkout(self.state))
        self.assertEqual((self.root / "cleaned").read_text(), "done\n")
        self.assertFalse(self.wt.exists())
        self.assertFalse(self.branch())

    def held_drop(self, during="true", held=lambda: None, locks=(record.recovery_lock,), **state):
        """A hand-back's drop under the run's locks. Its line needs both free, asks for
        the run's status and only then lets go of what the run's tests reserved."""
        self.state.update(state)
        self.write()
        self.status_line(during)
        with ExitStack() as stack:
            for lock in locks:
                stack.enter_context(lock(self.run_dir))
            worktrees._drop_told(self.state, self.told.append, self.run_dir)
            self.assertTrue(self.wt.exists() and self.reserved.exists())
            held()

    def status_line(self, during):
        shutil.copy(AK.parents[1] / "config.default.toml", config.HOME / "config.toml")
        self.reserved = self.root / "reserved"
        self.reserved.touch()
        (self.root / "during").write_text(
            f'set -e\nflock -n "{self.run_dir / record.RECOVERY_LOCK}" true\n'
            f'flock -n "{self.run_dir / record.DELIVERY_LOCK}" true\n'
            f'"{sys.executable}" "{AK}" run status {NAME}\n{during}\nrm "{self.reserved}"\n')

    def write(self, **changes):
        (self.run_dir / "run.json").write_text(json.dumps({**self.state, **changes}))

    def assert_line_ran(self, tree):
        log = self.run_dir / "cleanup.log"
        self.assertFalse(self.reserved.exists(), log.exists() and log.read_text())
        self.assertEqual(self.wt.exists(), tree, self.told)

    def branch(self):
        return self.git("branch", "--list", self.state["branch"])

    def claim(self):
        code = subprocess.run(["flock", "-n", self.run_dir / record.RECOVERY_LOCK, "true"]).returncode
        self.assertIn(code, (0, 1))
        return code == 0

    def test_a_clean_filter_can_read_its_runs_status_while_it_is_saved(self):
        self.write(state="stopped", merged=False)
        self.status_line("true")
        (self.repo / ".git/info/attributes").write_text("note filter=acme\n")
        self.git("config", "filter.acme.required", "true")
        self.git("config", "filter.acme.clean",
                 f'timeout 15 "{sys.executable}" "{AK}" run status {NAME} --json '
                 '< /dev/null > "$HOME/status.json" && sed s/draft/finished/')
        (self.wt / "note").write_text("draft\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(stop.cmd_clean([NAME]), 0)
        shown, = json.loads((self.root / "status.json").read_text())
        self.assertEqual((shown["run_id"], shown["state"]), (NAME, "stopped"))
        self.assertEqual(self.git("show", f"{self.state['branch']}:note"), "finished")
        self.assert_line_ran(tree=False)

    def test_a_new_launch_cannot_write_into_the_commit_of_the_attempt_being_cleaned(self):
        self.state.update(state="stopped", merged=False)
        self.write()
        self.status_line("echo cleaned > result")
        note = self.wt / "note"
        note.write_text("finished")
        add = gitcall.add_paths
        git_out = run.git_out

        def compete(*args, **kw):
            if self.claim():
                self.write(state="queued", pid=None, finished_at=None)
                note.write_text("successor")
            return add(*args, **kw)

        def remove(repo, *args, **kw):
            if args[:2] == ("worktree", "remove"):
                self.assertFalse(self.claim())
            return git_out(repo, *args, **kw)

        with (patch.object(gitcall, "add_paths", compete), patch.object(run, "git_out", remove),
              redirect_stdout(io.StringIO())):
            self.assertEqual(stop.cmd_clean([NAME]), 0)
        self.assertEqual(self.git("show", f"{self.state['branch']}:note"), "finished")
        self.assertEqual(self.git("show", f"{self.state['branch']}:result"), "cleaned")
        self.assertEqual(record.read_state(self.run_dir)["state"], "stopped")
        self.assert_line_ran(tree=False)

    def test_a_replacement_keeps_its_checkout_even_when_no_line_ran(self):
        self.state.update(state="error", merged=False)
        tip = self.git("rev-parse", self.state["branch"])

        def launch(*_args):
            with record.recovery_lock(self.run_dir, wait=False):
                self.write(state="queued", pid=None, finished_at=None)
                (self.wt / "note").write_text("successor")
            return cleaned

        for cleaned in (None, True):
            self.write()
            (self.wt / "note").unlink(missing_ok=True)
            with (self.subTest(cleaned=cleaned), patch.object(worktrees, "run_repo_cleanup", launch),
                  patch.object(gc, "unremovable", return_value=True)):
                self.assertIsNone(gc.drop_tree(self.state, self.wt, self.told.append))
                self.assertEqual((self.wt / "note").read_text(), "successor")
                self.assertEqual(self.git("rev-parse", self.state["branch"]), tip)
                self.assertNotIn("checkout_kept", record.read_state(self.run_dir))

    def test_clean_claims_the_receipt_it_read_even_without_a_run_id(self):
        self.state.pop("run_id")
        self.write(merged=False, state="stopped")
        (self.wt / "note").write_text("finished")
        restored = config.RUNS / "restored"
        restored.mkdir()
        link = config.WT / restored.name
        link.symlink_to(self.wt)
        for path in (self.wt, link):
            (restored / "run.json").write_text(json.dumps({**self.state, "worktree": str(path)}))
            with self.assertRaises(config.Error):
                stop.cmd_clean([restored.name])
        with (self.run_dir / record.RECOVERY_LOCK).open("a") as other:
            record.fcntl.flock(other, record.fcntl.LOCK_EX)
            with self.assertRaises(config.Error):
                stop.cmd_clean([NAME])
        self.assertFalse((self.run_dir / "cleanup.log").exists())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(stop.cmd_clean([NAME]), 0)
        self.assertEqual(self.git("show", f"{self.state['branch']}:note"), "finished")

    def test_only_the_finished_attempt_can_stage_work(self):
        self.state.update(state="stopped", merged=False)
        (self.wt / "note").write_text("successor")
        receipt = self.run_dir / "run.json"
        for change in ({"started_at": 900}, {"process_identity": {"boot": "b", "ticks": 1}},
                       {"worktree": str(self.root)}, {"branch": "ak/other"}, {"run_id": "other"},
                       {"state": "queued", "pid": None}, {"launch_pending": True}, {"slot_waiting": True},
                       None, {}):
            with self.subTest(change=change):
                if change:
                    self.write(**change)
                elif change is None:
                    receipt.unlink()
                else:
                    receipt.write_text("{")
                self.assertIsNone(worktrees.drop_checkout(self.state, self.told.append))
                self.assertFalse((self.run_dir / "cleanup.log").exists())
                self.assertEqual(self.git("status", "--porcelain", at=self.wt), "?? note")
                self.assertNotIn("checkout_kept", record.read_state(self.run_dir) or {})

    def test_cleanup_can_ask_for_its_status_after_release(self):
        lock = record.recovery_lock

        def claim(directory, *, wait=True, **kw):
            self.assertTrue(wait)   # a merged drop can wait for a reader finishing its status
            return lock(directory, wait=wait, **kw)

        with patch.object(record, "recovery_lock", claim):
            self.held_drop()
        self.assert_line_ran(tree=False)
        self.assertFalse(self.branch())

    def test_a_drop_under_the_delivery_lock_waits_until_no_reap_can_wait_for_it(self):
        self.held_drop(locks=(handback.delivery_lock,))
        self.assert_line_ran(tree=False)
        self.assertFalse(self.branch())

    def test_a_drop_under_both_locks_waits_for_the_outer_one(self):
        self.held_drop(locks=(record.recovery_lock, handback.delivery_lock))
        self.assert_line_ran(tree=False)

    def test_nested_and_repeated_asks_drop_once_even_when_the_hold_ends_in_an_error(self):
        def again():
            with record.recovery_lock(self.run_dir):
                worktrees._drop_told(self.state, self.told.append, self.run_dir)
            self.assertTrue(self.wt.exists())
            raise KeyError("acme")

        with patch.object(worktrees, "drop_checkout", wraps=worktrees.drop_checkout) as dropped:
            with self.assertRaisesRegex(KeyError, "acme"):
                self.held_drop(held=again)
        dropped.assert_called_once()
        self.assert_line_ran(tree=False)

    def test_without_the_receipt_the_drop_is_immediate(self):
        with (self.run_dir / record.RECOVERY_LOCK).open("a") as other:
            record.fcntl.flock(other, record.fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError), record.recovery_lock(self.run_dir, wait=False):
                self.fail("the receipt was held")
        self.drop("true", lambda: worktrees._drop_told(self.state, self.told.append, self.run_dir))
        self.assertFalse(self.wt.exists())

    def test_a_nan_clock_matches_only_an_unchanged_clock(self):
        for key in ("started_at", "finished_at", "interrupted_at"):
            with self.subTest(key=key):
                told = {**self.state, key: float("nan")}
                self.write(**told)
                self.assertTrue(worktrees._same_ending(told, record.read_state(self.run_dir)))
                for changed in (None, 1000, "NaN"):
                    self.assertFalse(worktrees._same_ending(told, {**told, key: changed}))

    def test_an_ending_that_changed_before_the_release_keeps_the_tree(self):
        receipt = self.run_dir / "run.json"
        for name, change in (
                ("resumed", lambda: self.write(state="running", finished_at=None)),
                ("another process", lambda: self.write(process_identity={"boot": "b", "ticks": 1})),
                ("another start", lambda: self.write(started_at=900.0)),
                ("another branch", lambda: self.write(branch="ak/acme-other")),
                ("kept", lambda: self.write(checkout_kept=True)),
                # the drop decided on its own copy, not on the dict its caller goes on changing
                ("the caller's dict", lambda: self.write(**(self.state.update(pid=2147483646) or {}))),
                ("missing", receipt.unlink),
                ("unreadable", lambda: receipt.write_text("{"))):
            with self.subTest(name):
                self.held_drop(held=change)
                self.assertTrue(self.wt.exists() and self.reserved.exists() and self.branch())
                self.assertFalse((self.run_dir / "cleanup.log").exists())

    def test_an_ending_that_changed_during_the_line_keeps_the_tree(self):
        receipt = self.run_dir / "run.json"
        for name, during in (
                ("another attempt", f"sed -i s/1000.0/2000.0/ '{receipt}'"),
                ("another process", f"sed -i s/2147483647/2147483646/ '{receipt}'"),
                ("unreadable", f"echo '{{' > '{receipt}'"),
                ("missing", f"rm '{receipt}'")):
            with self.subTest(name):
                (self.run_dir / "cleanup.log").unlink(missing_ok=True)
                self.held_drop(during)
                self.assert_line_ran(tree=True)
                self.assertTrue(self.branch())

    def test_work_the_line_wrote_reaches_the_branch_of_a_failed_run(self):
        self.held_drop("echo new > note", state="error", merged=False)
        self.assert_line_ran(tree=False)
        self.assertEqual(self.git("show", f"{self.state['branch']}:note"), "new")

    def stopped_in_line(self, *flags, then=""):
        self.held_drop(f'"{sys.executable}" "{AK}" run stop {NAME} {" ".join(flags)}\n'
                       f'test -f AGENTS.md\necho new > note\n{then}', state="error", merged=False)
        return record.read_state(self.run_dir)

    def test_a_stop_during_the_line_is_finished_by_the_drop_that_has_the_tree(self):
        state = self.stopped_in_line()
        self.assert_line_ran(tree=False)
        self.assertFalse(self.branch())
        self.assertEqual((state["state"], state["stop_kept"], state["branch_removed"]),
                         ("stopped", False, self.state["branch"]))

    def test_clean_finishes_a_stop_during_its_line_unless_the_owner_keeps_the_tree(self):
        self.clean_during_stop(state="error")

    def test_clean_finishes_a_stop_of_an_interrupted_run(self):
        self.clean_during_stop(state="interrupted", interrupted_at=1000.0, finished_at=None)

    def clean_during_stop(self, **state):
        self.state.update(merged=False, **state)
        for flags in ("--keep", ""):
            self.write()
            (self.run_dir / "cleanup.log").unlink(missing_ok=True)
            self.status_line(f'"{sys.executable}" "{AK}" run stop {NAME} {flags}')
            with self.subTest(flags=flags), redirect_stdout(io.StringIO()) as out:
                if flags:
                    with self.assertRaises(config.Error):
                        stop.cmd_clean([NAME])
                else:
                    self.assertEqual(stop.cmd_clean([NAME]), 0)
                    self.assertIn(f"branch {self.state['branch']} removed", out.getvalue())
                self.assert_line_ran(tree=bool(flags))
                self.assertEqual(bool(self.branch()), bool(flags))
                self.assertEqual(record.read_state(self.run_dir)["stop_kept"], bool(flags))

    def test_a_stop_during_the_line_records_no_deletion_git_refused(self):
        state = self.stopped_in_line(
            then=f'git -C "{self.repo}" checkout -q --ignore-other-worktrees {self.state["branch"]}')
        self.assert_line_ran(tree=False)
        self.assertTrue(self.branch())
        self.assertNotIn("branch_removed", state)

    def test_a_keeping_stop_during_the_line_keeps_the_tree_and_the_branch(self):
        state = self.stopped_in_line("--keep")
        self.assert_line_ran(tree=True)
        self.assertEqual((self.wt / "note").read_text(), "new\n")
        self.assertTrue(self.branch() and state["stop_kept"])

    def test_a_stop_of_another_attempt_during_the_line_decides_nothing_here(self):
        self.stopped_in_line(then=f"sed -i s/2147483647/2147483646/ '{self.run_dir}/run.json'")
        self.assert_line_ran(tree=True)
        self.assertTrue(self.branch())

    def end_in_error(self, during):
        """`drive` ends a resume whose slot claim fails, holding its receipt; whether the checkout
        was there each time it asked for its own scope's stop."""
        self.state.update(state="queued", resume_from="pass", slot_waiting=True, merged=False,
                          verdict="PASS", recovery_pending=False, finished_at=None, queued_at=1000.0,
                          title="fix api", scope="agentkit-run-x", job_id="job-1",
                          launched_session="acme", **record.process_owner())
        self.write()
        (self.run_dir / "task.md").write_text("# fix api\n")
        (self.root / "during").write_text(during)
        stops = []
        with (patch.object(gate, "_save_queue", side_effect=config.Error("cannot write the queue")),
              patch.object(orch, "stop_scope", lambda *_a, **_kw: stops.append(self.wt.exists())),
              patch.object(orch, "watching", return_value=True),
              patch.object(watch, "type_at_prompt", return_value=True),
              patch.object(watch, "is_preexisting", return_value=False),
              patch.object(browser, "close_owned"), patch.object(handback, "redress_seat"),
              patch.object(run, "redress_seat"),
              patch.dict(os.environ, AK_MAX_RUNS="1", AK_MIN_FREE_MB="0", AK_MAX_LOAD="0"),
              self.assertRaisesRegex(config.Error, "cannot write the queue")):
            run.drive({}, self.run_dir, {}, self.told.append, prior=self.state, validate=lambda _state: None)
        self.assertTrue((self.run_dir / "cleanup.log").exists(), self.told)
        return stops

    def test_an_error_ending_stops_its_scope_only_after_the_line_and_the_removal(self):
        self.assertEqual(self.end_in_error("true"), [False])

    def test_an_error_ending_never_stops_an_attempt_resumed_during_the_line(self):
        self.assertEqual(self.end_in_error(
            f"""sed -i 's/"finished_at": [0-9.]*/"finished_at": null/' '{self.run_dir}/run.json'"""), [])
        self.assertTrue(self.wt.exists())

    def test_transient_record_read_fault_preserves_project_cleanup_once(self):
        config.ENV.mkdir(parents=True, exist_ok=True)
        (config.ENV / "acme.env").write_text("RESOURCE=acme-job\n")
        for pr in (False, True):
            for when in ("before-claim", "after-claim"):
                with self.subTest(pr=pr, when=when):
                    name = f"20261219-0900-fault-{int(pr)}-{when}"
                    wt, run_dir = config.WT / name, config.RUNS / name
                    self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{name}")
                    run_dir.mkdir()
                    state = {**self.state, "run_id": name, "worktree": str(wt),
                             "branch": f"ak/{name}"}
                    if pr:
                        state["review_pr"] = "https://github.com/acme/widget/pull/7"
                    (run_dir / "run.json").write_text(json.dumps(state))
                    releases = self.root / f"releases-{name}"
                    (self.root / "during").write_text(
                        f'echo "${{RESOURCE:-wrong-job}}" >> "{releases}"\n')
                    failures = []

                    def transient(path):
                        claimed = (run_dir / "cleanup.log").exists()
                        want = claimed if when == "after-claim" else not claimed
                        if path == run_dir / "run.json" and want and not failures:
                            failures.append(path.name)
                            raise OSError(5, "Input/output error")

                    told = []
                    with (self.before_reads(transient),
                          patch.object(worktrees.worker, "kill_marked"),
                          patch.object(gc, "unremovable", return_value=True)):
                        self.assertIsNone(gc.drop_tree(state, wt, told.append))
                        self.assertEqual(failures, ["run.json"])
                        self.assertTrue(wt.exists())
                        self.assertEqual((run_dir / "cleanup.log").exists(), when == "after-claim")
                        self.assertEqual(releases.exists(), when == "after-claim")
                        self.assertTrue(worktrees.drop_checkout(state, told.append))
                    self.assertFalse(wt.exists())
                    self.assertEqual(releases.read_text().splitlines(), ["acme-job"])

    def test_a_checkout_changed_during_the_pre_claim_record_read_stays(self):
        for change in ("switch", "replace"):
            with self.subTest(change=change):
                name = f"20261219-0900-read-{change}"
                wt, run_dir = config.WT / name, config.RUNS / name
                self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{name}")
                run_dir.mkdir()
                state = {**self.state, "run_id": name, "worktree": str(wt), "branch": f"ak/{name}"}
                (run_dir / "run.json").write_text(json.dumps(state))
                (self.root / "during").write_text("true\n")
                draft, moved, told = wt / "draft", [], []

                def during_read(path):
                    if path == run_dir / "run.json" and not moved:
                        if change == "switch":
                            self.git("switch", "-qc", f"ak/next-{name}", at=wt)
                        else:
                            shutil.copytree(wt.rename(self.root / f"old-{name}"), wt)
                        draft.write_text("unsaved changes")
                        moved.append(True)

                with self.before_reads(during_read), patch.object(worktrees.worker, "kill_marked"):
                    self.assertIsNone(worktrees.drop_checkout(state, told.append))
                self.assertTrue(moved)
                self.assertEqual(draft.read_text(), "unsaved changes")
                self.assertTrue(any(f"left worktree {wt}" in line for line in told), told)

    def test_losing_the_cleanup_claim_during_record_read_refuses_removal(self):
        draft = self.wt / "draft"
        paths, moved, opened = retention.process_paths, [], []

        def editor(**kw):
            if kw.get("own_locks") and not opened:
                handle = self.enterContext(draft.open("w"))
                handle.write("unsaved edit")
                handle.flush()
                opened.append(handle)
            return paths(**kw)

        def overlap(path):
            if path == self.run_dir / "run.json" and not moved:
                moved.append(self.wt.rename(self.root / "old"))
                shutil.copytree(moved[0], self.wt)
                with (patch.object(retention, "process_dirs", return_value=[Path("/proc") / str(os.getpid())]),
                      patch.object(retention, "process_paths", editor)):
                    self.assertEqual(gc.sweep(self.told.append), [])

        with self.before_reads(overlap), patch.object(worktrees.worker, "kill_marked"):
            self.assertIsNone(self.drop("true"))
        self.assertTrue(moved and opened)
        self.assertGreater(os.fstat(opened[0].fileno()).st_nlink, 0)
        self.assertEqual(draft.read_text(), "unsaved edit")

    def test_transient_agents_or_env_read_fault_preserves_project_cleanup_once(self):
        env_file = config.ENV / "acme.env"
        env_file.write_text("RESOURCE=acme-job\n")
        read = Path.read_text
        for pr in (False, True):
            for name in ("AGENTS.md", "acme.env"):
                with self.subTest(pr=pr, file=name):
                    run_id = f"20261219-0900-io-{int(pr)}-{name.replace('.', '-')}"
                    wt, run_dir = config.WT / run_id, config.RUNS / run_id
                    self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{run_id}")
                    run_dir.mkdir()
                    state = {**self.state, "run_id": run_id, "worktree": str(wt),
                             "branch": f"ak/{run_id}"}
                    if pr:
                        state["review_pr"] = "https://github.com/acme/widget/pull/7"
                    (run_dir / "run.json").write_text(json.dumps(state))
                    releases = self.root / f"releases-{run_id}"
                    (self.root / "during").write_text(
                        f'echo "${{RESOURCE:-wrong-job}}" >> "{releases}"\n')
                    target, failures, told = (wt / name if name == "AGENTS.md" else env_file), [], []

                    def io_error(path, *args, **kw):
                        if path == target and not failures:
                            failures.append(path.name)
                            raise OSError(5, "Input/output error")
                        return read(path, *args, **kw)

                    with (patch.object(worktrees.worker, "kill_marked"),
                          patch.object(gc, "unremovable", return_value=True)):
                        with patch.object(Path, "read_text", io_error):
                            self.assertIsNone(gc.drop_tree(state, wt, told.append))
                        self.assertEqual(failures, [name])
                        self.assertTrue(wt.exists())
                        self.assertFalse(releases.exists())
                        self.assertFalse((run_dir / "cleanup.log").exists())
                        self.assertTrue(worktrees.drop_checkout(state, told.append))
                    self.assertFalse(wt.exists())
                    self.assertEqual(releases.read_text().splitlines(), ["acme-job"])

    def test_dangling_linked_env_or_agents_preserves_cleanup_until_restored(self):
        for kind in ("acme.env", "AGENTS.md"):
            with self.subTest(kind=kind):
                run_id = f"20261219-0900-link-{kind.replace('.', '-')}"
                wt, run_dir = config.WT / run_id, config.RUNS / run_id
                self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{run_id}")
                run_dir.mkdir()
                state = {**self.state, "run_id": run_id, "worktree": str(wt),
                         "branch": f"ak/{run_id}"}
                (run_dir / "run.json").write_text(json.dumps(state))
                releases = self.root / f"releases-{run_id}"
                (self.root / "during").write_text(
                    f'echo "${{RESOURCE:-wrong-job}}" >> "{releases}"\n')
                env_file = config.ENV / "acme.env"
                env_file.unlink(missing_ok=True)
                if kind == "acme.env":
                    target = self.root / f"target-{run_id}"
                    target.write_text("RESOURCE=acme-job\n")
                    env_file.symlink_to(target)
                else:
                    env_file.write_text("RESOURCE=acme-job\n")
                    target = self.root / f"target-{run_id}"
                    target.write_text((wt / "AGENTS.md").read_text())
                    (wt / "AGENTS.md").unlink()
                    (wt / "AGENTS.md").symlink_to(target)
                moved = target.rename(self.root / f"offline-{run_id}")
                told = []
                with (patch.object(worktrees.worker, "kill_marked"),
                      patch.object(gc, "unremovable", return_value=True)):
                    self.assertIsNone(gc.drop_tree(state, wt, told.append))
                    self.assertTrue(wt.exists())
                    self.assertFalse(releases.exists())
                    self.assertFalse((run_dir / "cleanup.log").exists())
                    moved.rename(target)
                    self.assertTrue(worktrees.drop_checkout(state, told.append))
                self.assertFalse(wt.exists())
                self.assertEqual(releases.read_text().splitlines(), ["acme-job"])

    def test_transient_rotation_or_linked_declaration_fault_preserves_cleanup(self):
        real_open = Path.open
        for kind in ("acme.env", "AGENTS.md", "env-dir", "parent-is-file", "target-is-dir"):
            with self.subTest(kind=kind):
                run_id = f"20261219-0900-rot-{kind.replace('.', '-')}"
                wt, run_dir = config.WT / run_id, config.RUNS / run_id
                self.git("worktree", "add", "-q", str(wt), "-b", f"ak/{run_id}")
                run_dir.mkdir()
                state = {**self.state, "run_id": run_id, "worktree": str(wt),
                         "branch": f"ak/{run_id}"}
                (run_dir / "run.json").write_text(json.dumps(state))
                releases = self.root / f"releases-{run_id}"
                (self.root / "during").write_text(
                    f'echo "${{RESOURCE:-wrong-job}}" >> "{releases}"\n')
                env_dir = self.root / f"env-{run_id}"
                env_dir.mkdir()
                env_file = env_dir / "acme.env"
                env_file.write_text("RESOURCE=acme-job\n")
                told = []
                with (patch.object(config, "ENV", env_dir),
                      patch.object(worktrees.worker, "kill_marked"),
                      patch.object(gc, "unremovable", return_value=True)):
                    if kind in ("acme.env", "AGENTS.md", "env-dir"):
                        target = wt / "AGENTS.md" if kind == "AGENTS.md" else env_file
                        if kind == "env-dir":
                            backing = env_dir.rename(self.root / f"settings-{run_id}")
                            env_dir.symlink_to(backing)
                        else:
                            backing = target
                        outages = []

                        def rotating(path, *args, **kw):
                            if path != target or outages:
                                return real_open(path, *args, **kw)
                            saved = backing.rename(self.root / f"backup-{run_id}")
                            try:
                                return real_open(path, *args, **kw)
                            except FileNotFoundError:
                                outages.append(kind)
                                raise
                            finally:
                                saved.rename(backing)

                        with patch.object(Path, "open", rotating):
                            self.assertIsNone(gc.drop_tree(state, wt, told.append))
                        self.assertEqual(outages, [kind])
                    else:
                        folder = self.root / f"shared-{run_id}"
                        folder.mkdir()
                        declaration = wt / "AGENTS.md"
                        target = declaration.rename(folder / "rules")
                        declaration.symlink_to(target)
                        broken = folder if kind == "parent-is-file" else target
                        saved = broken.rename(self.root / f"backup-{run_id}")
                        broken.touch() if broken == folder else broken.mkdir()
                        try:
                            self.assertIsNone(gc.drop_tree(state, wt, told.append))
                        finally:
                            broken.unlink() if broken == folder else broken.rmdir()
                            saved.rename(broken)
                    self.assertTrue(wt.exists())
                    self.assertFalse(releases.exists())
                    self.assertFalse((run_dir / "cleanup.log").exists())
                    self.assertTrue(worktrees.drop_checkout(state, told.append))
                self.assertFalse(wt.exists())
                self.assertEqual(releases.read_text().splitlines(), ["acme-job"])

    def test_omitted_run_id_still_runs_cleanup_and_checks_locked_receipt(self):
        for how in ("release", "settle", "stop"):
            for resumed in (False, True):
                with self.subTest(how=how, resumed=resumed):
                    name = f"20261219-0900-no-id-{how}-{int(resumed)}"
                    wt = config.WT / name if resumed else self.root / f"wt-{name}"
                    run_dir = config.RUNS / name
                    branch = f"ak/{name}"
                    self.git("worktree", "add", "-q", str(wt), "-b", branch)
                    run_dir.mkdir()
                    state = {k: v for k, v in self.state.items() if k != "run_id"}
                    state.update(worktree=str(wt), branch=branch, launched_session="acme")
                    if how == "stop":
                        state.update(state="running", merged=False, finished_at=None)
                    receipt = run_dir / "run.json"
                    receipt.write_text(json.dumps(state))
                    marker = self.root / f"releases-{name}"
                    next_state = self.root / f"resumed-{name}.json"
                    next_state.write_text(json.dumps({**state, "state": "queued", "pid": None,
                                                      "finished_at": None, "slot_waiting": True}))
                    during = f'echo done >> "{marker}"\n'
                    if resumed:
                        during += f'cp "{next_state}" "{receipt}"\n'
                    (self.root / "during").write_text(during)
                    with (patch.object(worktrees.worker, "kill_marked"),
                          patch.object(browser, "close_owned"),
                          patch.object(stop, "stop_owned_runs"),
                          patch.object(stop, "_stop_processes"),
                          patch.object(handback, "redress_seat"),
                          patch.object(handback, "record_result"),
                          patch.object(stop.transitions, "history_finish")):
                        if how == "release":
                            stop.release_session("acme")
                        elif how == "settle":
                            worktrees.settle_run(state, run_dir, self.told.append)
                        else:
                            stop.end(run_dir, keep=False, why="stopped")
                    self.assertEqual(marker.read_text().splitlines(), ["done"])
                    self.assertEqual(wt.exists(), resumed)
                    self.assertEqual(bool(self.git("branch", "--list", branch)), resumed)

    def test_stale_removal_refuses_before_claiming_cleanup_when_successor_replaced_receipt(self):
        for how in ("release", "settle", "stop"):
            with self.subTest(how=how):
                name = f"20261219-0900-stale-{how}"
                wt, run_dir = config.WT / name, config.RUNS / name
                branch = f"ak/{name}"
                self.git("worktree", "add", "-q", str(wt), "-b", branch)
                run_dir.mkdir()
                state = {k: v for k, v in self.state.items() if k != "run_id"}
                state.update(worktree=str(wt), branch=branch, launched_session="acme")
                if how == "release":
                    state.update(state="fail", verdict="FAIL", merged=False)
                elif how == "stop":
                    state.update(state="running", merged=False, finished_at=None)
                (run_dir / "run.json").write_text(json.dumps(state))
                lease = self.root / f"lease-{name}"
                (self.root / "during").write_text(f'rm -f "{lease}"\n')

                def replace_then(fn):
                    def wrapped(old, *args, **kw):
                        with record.recovery_lock(run_dir):
                            (run_dir / "run.json").write_text(json.dumps({
                                **old, "run_id": name, "state": "running", "finished_at": None,
                                **record.process_owner(os.getppid())}))
                            lease.touch()
                        return fn(old, *args, **kw)
                    return wrapped

                with (patch.object(worktrees, "drop_checkout", replace_then(worktrees.drop_checkout)),
                      patch.object(worktrees, "stop_checkout",
                                   replace_then(worktrees.stop_checkout) if how == "stop"
                                   else worktrees.stop_checkout),
                      patch.object(worktrees.worker, "kill_marked"),
                      patch.object(browser, "close_owned"),
                      patch.object(stop, "stop_owned_runs"),
                      patch.object(stop, "_stop_processes"),
                      patch.object(handback, "redress_seat"),
                      patch.object(handback, "record_result"),
                      patch.object(stop.transitions, "history_finish")):
                    if how == "release":
                        stop.release_session("acme")
                    elif how == "settle":
                        worktrees.settle_run(state, run_dir, self.told.append)
                    else:
                        stop.end(run_dir, keep=False, why="stopped")
                self.assertEqual(record.read_state(run_dir)["state"], "running")
                self.assertTrue(wt.exists())
                self.assertTrue(self.git("branch", "--list", branch))
                self.assertFalse((run_dir / "cleanup.log").exists())
                self.assertTrue(lease.exists())

    def test_unestablished_ownership_refuses_while_abort_path_drops_unrecorded(self):
        wt = self.root / "unowned"
        branch = "ak/unowned"
        self.git("worktree", "add", "-q", str(wt), "-b", branch)
        (self.root / "during").write_text(f'echo done >> "{self.root / "unowned-cleaned"}"\n')
        for state in (
                {"repo": str(self.repo), "worktree": str(wt), "branch": branch,
                 "state": "pass", "merged": True, "pid": 2147483647},
                {"run_id": "missing-run", "repo": str(self.repo), "worktree": str(wt),
                 "branch": branch, "state": "pass", "merged": True, "pid": 2147483647}):
            for keep in (False, True):
                with self.subTest(run_id=state.get("run_id"), keep=keep):
                    told = []
                    self.assertIsNone(worktrees.stop_checkout(state, told.append, keep_branch=keep))
                    self.assertTrue(wt.exists())
                    self.assertTrue(self.git("branch", "--list", branch))
                    self.assertFalse((self.root / "unowned-cleaned").exists())
        # The abort path drops a genuinely unrecorded checkout even if its run directory
        # already holds a stopped receipt that never recorded the paths.
        abort_wt, abort_run = config.WT / "aborted-launch", config.RUNS / "aborted-launch"
        abort_branch = "ak/aborted-launch"
        self.git("worktree", "add", "-q", str(abort_wt), "-b", abort_branch)
        abort_run.mkdir()
        (abort_run / "run.json").write_text(json.dumps({"run_id": "aborted-launch", "state": "stopped"}))
        worktrees.drop_unrecorded_checkout(self.repo, abort_wt, abort_branch, self.told.append)
        self.assertFalse(abort_wt.exists())
        self.assertEqual(self.git("branch", "--list", abort_branch), "")
        self.assertFalse((abort_run / "cleanup.log").exists())
        self.assertFalse((self.root / "unowned-cleaned").exists())

    def test_expired_interrupted_run_with_slot_waiting_still_collects(self):
        then = time.time() - 35 * 86400
        self.write(state="queued", merged=False, finished_at=None, resume_from="fail",
                   slot_waiting=True, queued_at=then - 1800,
                   deaths=[{"at": at, "pid": pid, "resumed_at": at}
                           for at, pid in ((then - 1500, 99999997), (then - 800, 99999998))])
        with (patch.object(time, "time", return_value=then),
              patch.object(watch, "_run_working", return_value=False),
              patch.object(handback, "memory_cap_reason", return_value=None),
              patch.object(handback, "notify_recovery"),
              patch.object(watch, "launch_resume")):
            watch.resume_dead_loops(now=then)
        cur = record.read_state(self.run_dir)
        self.assertEqual((cur["state"], cur.get("slot_waiting")), ("interrupted", True))
        (self.root / "during").write_text('touch "$HOME/released"\n')
        with patch.object(worktrees.worker, "kill_marked"):
            gc.gc(self.told.append)
        self.assertFalse(self.wt.exists())
        self.assertFalse(self.run_dir.exists())
        self.assertEqual(self.branch(), self.state["branch"])
        self.assertTrue((self.root / "released").exists())

    def test_checkout_replaced_while_waiting_for_recovery_lock_skips_cleanup(self):
        (self.root / "during").write_text('rm "$HOME/$(cat lease-id)"\n')
        (self.wt / "lease-id").write_text("original")
        (self.root / "original").touch()
        moved, lock = self.root / "moved", record.recovery_lock

        @contextmanager
        def move_before_lock(directory, **kw):
            if directory == self.run_dir and not moved.exists():
                self.git("worktree", "move", self.wt, moved)
                self.git("worktree", "add", "-q", "-b", "ak/other", self.wt)
                (self.wt / "lease-id").write_text("replacement")
                (self.root / "replacement").touch()
            with lock(directory, **kw) as held:
                yield held

        with (patch.object(record, "recovery_lock", move_before_lock),
              patch.object(worktrees.worker, "kill_marked"),
              patch.object(browser, "close_owned")):
            worktrees.settle_run(self.state, self.run_dir, self.told.append)
        self.assertTrue((self.root / "original").exists())
        self.assertTrue((self.root / "replacement").exists())
        self.assertTrue(self.wt.exists())
        self.assertFalse((self.run_dir / "cleanup.log").exists())

    def test_unreadable_receipt_on_save_failure_refuses_cleanly(self):
        self.state.update(state="stopped", merged=False)
        self.state.pop("run_id")
        self.write()
        (self.wt / "draft").write_text("unsaved")
        (Path(self.git("rev-parse", "--absolute-git-dir", at=self.wt)) / "index.lock").touch()
        reads = []

        def transient(path):
            if path == self.run_dir / "run.json":
                reads.append(path)
                if len(reads) == 2:
                    raise OSError(5, "Input/output error")

        with (self.before_reads(transient),
              worktrees.removal_pass() as refused,
              patch.object(worktrees.worker, "kill_marked")):
            result = worktrees.drop_checkout(
                self.state, self.told.append, keep_branch=True, run_dir=self.run_dir)
            self.assertIsNone(result)
            self.assertIn(self.wt, refused)
            self.assertIn(self.run_dir, refused)
        self.assertEqual(len(reads), 2)
        # The claim's own read failing would say that run.json cannot be read.
        self.assertIn("its run changed or cannot be verified", self.told[-1])
        self.assertEqual((self.wt / "draft").read_text(), "unsaved")

    def test_fresh_cleanup_does_not_rescan_marked_processes_after_verification(self):
        for deferred in (False, True):
            with self.subTest(deferred=deferred):
                name = f"20261219-0900-no-rescan-{int(deferred)}"
                wt, run_dir = config.WT / name, config.RUNS / name
                branch = f"ak/{name}"
                self.git("worktree", "add", "-q", str(wt), "-b", branch)
                run_dir.mkdir()
                state = {**self.state, "run_id": name, "worktree": str(wt), "branch": branch}
                (run_dir / "run.json").write_text(json.dumps(state))
                (self.root / "during").write_text("echo released\n")
                under_lock = []

                def scan(_mark, **kw):
                    if "exact" in kw and str(run_dir) in record.held_locks():
                        under_lock.append(True)
                    return []

                with (patch.object(worktrees.worker, "marked_pids", scan),
                      patch.object(browser, "close_owned")):
                    with record.recovery_lock(run_dir) if deferred else nullcontext():
                        worktrees.settle_run(state, run_dir, self.told.append)
                self.assertEqual(under_lock, [])
                self.assertFalse(wt.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
