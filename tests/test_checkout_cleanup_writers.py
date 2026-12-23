"""A checkout goes once its `cleanup:` line, and all that line started, is over.

The lines are real shells and detached children, held on a FIFO; the collector's look at the
processes finds none of them (`CheckoutRemoval.setUp`).
"""

import errno
import os
import signal
import threading
import time
import unittest
from unittest.mock import patch

import test_checkout_removal_keeps_work as removal
from test_checkout_removal_keeps_work import gc, worktrees
from agentkit import worker

# Its child is in a session of its own, with none of the line's descriptors and none of its output.
DETACH = """import subprocess as s, sys
s.Popen(["bash", "-c", "read _ < " + sys.argv[1] + "; echo late > late.txt"],
        start_new_session=True, stdin=s.DEVNULL, stdout=s.DEVNULL, stderr=s.DEVNULL)
"""


class CleanupWriters(unittest.TestCase):
    git = removal.CheckoutRemoval.git
    checkout = removal.CheckoutRemoval.checkout

    def setUp(self):
        removal.CheckoutRemoval.setUp(self)
        self.go = self.root / "go"
        os.mkfifo(self.go)
        self.addCleanup(self.release)
        (self.root / "detach.py").write_text(DETACH)

    def release(self):
        """Lets whatever reads the FIFO go on, and never waits for a reader."""
        go = os.open(self.go, os.O_RDWR)
        os.write(go, b"\n")
        os.close(go)

    def declare(self, line, name="fix-api"):
        line = f"echo ran >> {self.root}/ran; " + line.format(root=self.root, go=self.go)
        (self.repo / "AGENTS.md").write_text(f"---\ncleanup: {line}\n---\n")
        self.git(self.repo, "add", "AGENTS.md")
        self.git(self.repo, "commit", "-qm", "Declare")
        return self.checkout(name)

    def cut_off(self, line, number):
        """What a removal leaves whose own process gets that signal once its line has begun."""
        _, wt, state = self.declare(line)
        if not (ak := os.fork()):
            try:
                worktrees.stop_checkout(state, lambda _: None, keep_branch=True)
            finally:
                os._exit(0)
        self.until((self.root / "begun").exists)
        os.kill(ak, number)
        os.waitpid(ak, 0)
        return wt, state

    def remove(self, state, wanted):
        lines = []
        self.assertIs(worktrees.stop_checkout(state, lines.append, keep_branch=True), wanted, lines)
        self.assertEqual("another removal" in "".join(lines), wanted is None, lines)

    def until(self, held):
        deadline = time.monotonic() + 60
        while not held():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def assert_saved(self, wt, state, late="late"):
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}:late.txt"), late)
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}:tracked.txt"), "base")
        self.assertEqual((self.root / "ran").read_text(), "ran\n")

    def assert_ended(self):
        """Nothing reads the FIFO any more, so all the line started is gone."""
        with self.assertRaises(OSError) as refused:
            os.close(os.open(self.go, os.O_WRONLY | os.O_NONBLOCK))
        self.assertEqual(refused.exception.errno, errno.ENXIO)

    def test_a_detached_writer_is_waited_for(self):
        _, wt, state = self.declare("rm tracked.txt AGENTS.md; python3 {root}/detach.py {go}")
        look, missed = worker.marked_pids, [[]]

        def looked(*args, **kwargs):
            if missed:
                return missed.pop()     # the first look comes as the child loads its program
            if found := look(*args, **kwargs):
                self.release()          # only once ak has seen it there does it write
            return found

        with patch.object(worker, "marked_pids", looked):
            self.remove(state, True)
        self.assert_saved(wt, state)

    def test_a_reap_and_a_second_removal_leave_a_running_line_alone(self):
        directory, wt, state = self.declare("rm tracked.txt; echo half > late.txt; "
                                            "read _ < {go}; echo whole > late.txt")
        first = threading.Thread(target=self.remove, args=(dict(state), True))
        first.start()
        self.until((wt / "late.txt").exists)
        self.assertTrue(worker.kill_marked(worker.run_marker(state["run_id"])))     # as a reap does
        head = self.git(self.repo, "rev-parse", state["branch"])
        with worktrees.removal_pass() as refused:
            self.remove(state, None)
        self.assertEqual(refused, {wt, directory})      # the rest of that pass leaves both alone
        with patch.object(gc, "unremovable", return_value=True):
            self.assertIsNone(gc.drop_tree(state, wt, lambda _: None))
            self.assertNotIn(str(wt), gc.gc(lambda _: None))
        self.assertTrue(directory.is_dir())
        self.assertFalse((wt / "tracked.txt").exists())
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), head)
        self.until(lambda: self.release() or not first.is_alive())
        self.assert_saved(wt, state, "whole")

    def test_the_next_removal_ends_a_line_whose_ak_was_killed(self):
        wt, state = self.cut_off("rm tracked.txt; echo late > late.txt; touch {root}/begun; "
                                 "read _ < {go}; echo never > late.txt", signal.SIGKILL)
        self.remove(state, True)
        self.assert_ended()
        self.assert_saved(wt, state)

    def test_an_interrupted_removal_ends_its_line(self):
        self.cut_off("bash -c 'touch {root}/begun; read _ < {go}'; true", signal.SIGINT)
        self.assert_ended()

    def test_what_outlives_the_limit_is_ended(self):
        for name, line in (("shell", "bash -c 'read _ < {go}'; true"), ("child", "read _ < {go} &")):
            with self.subTest(name), patch.object(worktrees, "CLEANUP_LIMIT", 1):
                _, wt, state = self.declare(line, name)
                self.remove(state, True)
                self.assertFalse(wt.exists())
                self.assert_ended()


if __name__ == "__main__":
    unittest.main()
