"""A kept branch's removal trusts only a checkout inventory Git finished reading.

Real Git repositories, with one inventory read failing as a broken Git would: exit 128,
no output, a diagnostic.  The checkout stays under its hold until a later attempt reads it.
"""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_checkout_removal_keeps_work as removal
from agentkit import gitcall, record, worktrees

DIAGNOSTIC = "fatal: index file corrupt"
STAGES = {"tracked": lambda cmd: "diff" in cmd and "--cached" not in cmd,
          "untracked": lambda cmd: "--others" in cmd,
          "ignore rules": lambda cmd: "check-ignore" in cmd}


class InventoryFailure(unittest.TestCase):
    setUp = removal.CheckoutRemoval.setUp
    git = removal.CheckoutRemoval.git
    checkout = removal.CheckoutRemoval.checkout
    edit = removal.CheckoutRemoval.edit
    assert_saved = removal.CheckoutRemoval.assert_saved

    def failing(self, stage, reads):
        """Git as it is, except that `stage` fails in the inventories `reads` (1: before saving,
        2: verification), each starting with its tracked listing."""
        real, inventories = gitcall.tool_run, []

        def tool_run(cmd, *args, **kwargs):
            if STAGES["tracked"](cmd):
                inventories.append(cmd)
            if STAGES[stage](cmd) and len(inventories) in reads:
                return 128, "", DIAGNOSTIC
            return real(cmd, *args, **kwargs)
        return patch.object(gitcall, "tool_run", tool_run)

    def test_a_failed_read_keeps_the_checkout_until_git_reads_it(self):
        for case, (stage, reads) in enumerate((
                ("tracked", {1}), ("untracked", {1}), ("ignore rules", {1}),
                ("tracked", {2}), ("untracked", {2}), ("untracked", {1, 2}))):
            with self.subTest(stage=stage, reads=reads):
                directory, wt, state = self.checkout(f"fix-api-{case}")
                self.edit(wt)
                lines = []
                with self.failing(stage, reads):
                    self.assertFalse(worktrees.stop_checkout(state, lines.append, keep_branch=True))
                self.assertEqual((wt / "new file.txt").read_text(), "new work\n")
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith(f"WARN left worktree {wt}: "))
                self.assertTrue(lines[0].endswith(DIAGNOSTIC))
                self.assertTrue(state["checkout_kept"])
                self.assertTrue(record.read_state(directory)["checkout_kept"])

                self.assertTrue(worktrees.stop_checkout(state, lines.append, keep_branch=True))
                self.assert_saved(wt, state)

    def test_a_name_like_pathspec_magic_is_read_as_work(self):
        directory, wt, state = self.checkout()
        (wt / ":(draft)notes.md").write_text("draft\n")
        self.assertTrue(worktrees.stop_checkout(state, self.fail, keep_branch=True))
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}::(draft)notes.md"), "draft")
        self.assertFalse(record.read_state(directory).get("checkout_kept"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
