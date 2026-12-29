"""A kept branch's removal trusts only a checkout inventory Git finished reading.

Real Git repositories, with one inventory read failing as a broken Git would: exit 128,
no output, a diagnostic.  The checkout stays under its hold until a later attempt reads it.
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_checkout_removal_keeps_work as removal
from agentkit import gc, gitcall, record, stop, worktrees

DIAGNOSTIC = "fatal: index file corrupt"
STAGES = {"tracked": lambda cmd: "diff" in cmd and "--ignore-submodules=dirty" in cmd,
          "untracked": lambda cmd: "--others" in cmd,
          "ignore rules": lambda cmd: "check-ignore" in cmd,
          "staged diff": lambda cmd: "diff" in cmd and "--cached" in cmd,
          "index diff": lambda cmd: "diff" in cmd and cmd[-2:] == ["-z", "--"]}


class InventoryFailure(unittest.TestCase):
    setUp = removal.CheckoutRemoval.setUp
    git = removal.CheckoutRemoval.git
    checkout = removal.CheckoutRemoval.checkout
    edit = removal.CheckoutRemoval.edit
    assert_saved = removal.CheckoutRemoval.assert_saved

    def failing(self, stage, reads, *, seen=None, code=128):
        """Git as it is, except that `stage` fails in the inventories `reads` (1: before saving,
        2: verification), each starting with its tracked listing against a commit."""
        real, inventories = gitcall.tool_run, []

        def tool_run(cmd, *args, **kwargs):
            if STAGES["tracked"](cmd):
                inventories.append(cmd)
                if seen is not None:
                    seen.append(cmd)
            if STAGES[stage](cmd) and (reads is None or len(inventories) in reads):
                return code, "", DIAGNOSTIC
            return real(cmd, *args, **kwargs)
        return patch.object(gitcall, "tool_run", tool_run)

    def test_a_failed_read_keeps_the_checkout_until_git_reads_it(self):
        for case, (stage, reads) in enumerate((
                ("tracked", {1}), ("untracked", {1}), ("ignore rules", {1}),
                ("tracked", {2}), ("untracked", {2}), ("untracked", {1, 2}))):
            with self.subTest(stage=stage, reads=reads):
                directory, wt, state = self.checkout(f"fix-api-{case}")
                self.edit(wt)
                tip = self.git(self.repo, "rev-parse", state["branch"])
                lines, seen = [], []
                with self.failing(stage, reads, seen=seen):
                    self.assertFalse(worktrees.stop_checkout(state, lines.append, keep_branch=True))
                self.assertEqual(len(seen), min(reads))
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), tip)
                self.assertEqual((wt / "new file.txt").read_text(), "new work\n")
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith(f"WARN left worktree {wt}: "))
                self.assertTrue(lines[0].endswith(DIAGNOSTIC))
                self.assertTrue(state["checkout_kept"])
                self.assertTrue(record.read_state(directory)["checkout_kept"])

                self.assertTrue(worktrees.stop_checkout(state, lines.append, keep_branch=True))
                self.assert_saved(wt, state)

    def test_a_checkout_that_goes_after_all_is_not_recorded_as_kept(self):
        for branch_stays in (True, False):
            with self.subTest(branch_stays=branch_stays):
                directory, wt, state = self.checkout(f"fix-api-{branch_stays}".lower())
                self.edit(wt)
                with self.failing("tracked", {1}):
                    self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
                self.assertTrue(record.read_state(directory)["checkout_kept"])
                self.assertTrue(worktrees.stop_checkout(state, self.fail, keep_branch=branch_stays))
                self.assertEqual((state["checkout_kept"], record.read_state(directory)["checkout_kept"]),
                                 (False, False))

    def stop_run(self, directory):
        with (patch.object(stop, "_stop_processes"), patch.object(stop.transitions, "history_finish"),
              patch.object(stop.handback, "record_result")):
            stop.end(directory, keep=False, why="stopped by the user")

    def test_an_inaccessible_checkout_stays_held_at_session_release(self):
        directory, wt, state = self.checkout(state="error", launched_session="acme", checkout_kept=True)
        self.edit(wt)
        self.git(self.repo, "worktree", "lock", str(wt))
        mode = wt.parent.stat().st_mode
        wt.parent.chmod(0)
        try:
            self.stop_run(directory)
            stop.release_session("acme")
        finally:
            wt.parent.chmod(mode)
        saved = record.read_state(directory)
        self.assertTrue(saved["checkout_kept"])
        self.assertFalse(record.branch_gone(saved))
        worktrees.settle_run(saved, directory, self.fail)
        self.assertEqual((wt / "tracked.txt").read_text(), "fixed\n")
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}:tracked.txt"), "base")

    def test_removal_clears_the_hold_even_without_a_run_id(self):
        for ending in ("blocked", "error", "not_needed", "pass"):
            with self.subTest(ending=ending):
                directory, wt, state = self.checkout(ending, state=ending, merged=ending == "pass",
                                                     launched_session="acme", checkout_kept=True)
                directory = directory.rename(directory.with_name("restored-" + ending))
                del state["run_id"]
                record.save_state(directory, state)
                if ending == "blocked":
                    stop.release_session("acme")
                elif ending == "error":
                    self.stop_run(directory)
                else:
                    worktrees.settle_run(state, directory, self.fail)
                self.assertFalse(wt.exists())
                saved = record.read_state(directory)
                if ending == "blocked":
                    self.assertTrue(saved["branch_removed"])
                self.assertFalse(saved["checkout_kept"])

    def test_collection_clears_the_hold_when_it_finishes_a_timed_out_removal(self):
        call = gitcall.run_capped

        def timeout(cmd, **kw):
            if cmd[3:5] == ["worktree", "remove"]:
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return call(cmd, **kw)

        for case in ("collector", "sweep"):
            with self.subTest(case=case):
                directory, wt, state = self.checkout(case, state="pass", verdict="PASS",
                                                     merged=True, checkout_kept=True)
                (wt / "__pycache__").mkdir(mode=0o555)
                with patch.object(gitcall, "run_capped", timeout):
                    if case == "sweep":
                        self.assertIn(str(wt), [item["path"] for item in gc.sweep(lambda _: None)])
                    else:
                        self.assertTrue(gc.drop_tree(state, wt, lambda _: None))
                        self.assertFalse(state["checkout_kept"])
                self.assertFalse(wt.exists())
                self.assertFalse(record.read_state(directory)["checkout_kept"])

    def test_git_errors_after_removal_do_not_leave_a_hold(self):
        call = gitcall.run_capped
        for case, op in enumerate((["worktree", "remove"], ["worktree", "prune"], ["branch", "-D"])):
            with self.subTest(op=op):
                directory, wt, state = self.checkout(f"fix-api-{case}", checkout_kept=True)
                self.edit(wt)
                keep = op[0] != "branch"
                if not keep:
                    self.assertTrue(worktrees.preserve_checkout(state, wt, self.fail))

                def fail(cmd, **kw):
                    if cmd[3:5] != op:
                        return call(cmd, **kw)
                    if op[1] == "remove":
                        self.assertEqual(call(cmd, **kw).returncode, 0)
                        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
                    raise BlockingIOError("cannot start git")

                warnings = []
                with patch.object(gitcall, "run_capped", fail):
                    gc.drop_tree(state, wt, warnings.append, keep_branch=keep)
                self.assertTrue(warnings)
                self.assert_saved(wt, state)
                self.assertFalse(state["checkout_kept"])
                self.assertFalse(record.read_state(directory)["checkout_kept"])

    def test_a_failed_index_comparison_keeps_stopped_and_merged_checkouts(self):
        for stage in ("staged diff", "index diff"):
            for merged, code in ((False, 128), (False, 0), (True, 128), (True, 0)):
                with self.subTest(stage=stage, merged=merged, code=code):
                    tag = f"cmp-{stage.split()[0]}-{'m' if merged else 's'}-{code}"
                    directory, wt, state = self.checkout(
                        tag, state="pass" if merged else "stopped",
                        verdict="PASS" if merged else None, merged=merged)
                    self.edit(wt)
                    tip = self.git(self.repo, "rev-parse", state["branch"])
                    lines = []
                    with self.failing(stage, None, code=code):
                        worktrees.settle_run(state, directory, lines.append)
                    self.assertTrue(wt.exists())
                    self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), tip)
                    self.assertEqual(len(lines), 1)
                    self.assertTrue(lines[0].startswith(f"WARN left worktree {wt}: "))
                    self.assertTrue(lines[0].endswith(DIAGNOSTIC))
                    if not merged:
                        self.assertTrue(record.read_state(directory)["checkout_kept"])
                        self.assertTrue(worktrees.stop_checkout(state, lines.append, keep_branch=True))
                        self.assert_saved(wt, state)
                    else:
                        worktrees.settle_run(state, directory, lines.append)
                        self.assertFalse(wt.exists())

    def test_a_name_like_pathspec_magic_is_read_as_work(self):
        directory, wt, state = self.checkout()
        (wt / ":(draft)notes.md").write_text("draft\n")
        self.assertTrue(worktrees.stop_checkout(state, self.fail, keep_branch=True))
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}::(draft)notes.md"), "draft")
        self.assertFalse(record.read_state(directory).get("checkout_kept"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
