"""An interrupt inside Popen must leave neither Bash nor its background job behind."""

from contextlib import suppress
import ctypes
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import plan


class PlanCheckSpawn(unittest.TestCase):
    def test_interrupted_spawn(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            for leader in ("exit", "wait"):
                with self.subTest(signal=sig.name, leader=leader), tempfile.TemporaryDirectory() as home:
                    subprocess.run([sys.executable, __file__, "--probe", sig.name, leader],
                                   env={"HOME": home, "PATH": os.defpath}, check=True, timeout=30)

    def probe(self, sig, leader):
        self.assertEqual(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0), 0)  # PR_SET_CHILD_SUBREAPER
        real_popen = subprocess.Popen
        shell = child = None

        def interrupt(args, **kw):
            nonlocal shell, child
            kw["stdout"] = subprocess.PIPE
            shell = real_popen(args, **kw)
            with shell.stdout:
                child = os.pidfd_open(int(shell.stdout.readline()))
            if leader == "exit":
                os.waitid(os.P_PID, shell.pid, os.WEXITED | os.WNOWAIT)
            else:
                self.assertIsNone(shell.poll())
            self.assertFalse(select.select([child], [], [], 0)[0])
            signal.pthread_kill(threading.main_thread().ident, sig)
            return shell

        # Enter the plan's SIGTERM handler without needing a Git remote.
        git = subprocess.CompletedProcess([], 0, stdout="main")
        cancelled = KeyboardInterrupt if sig == signal.SIGINT else SystemExit
        try:
            with (patch.object(plan.gitcall, "no_auto_gc"),
                  patch.object(subprocess, "run", return_value=git),
                  plan.default_branch(Path.home()) as (_, env, _),
                  patch.object(plan, "CHECK_LIMIT", 5),
                  patch.object(subprocess, "Popen", interrupt)):
                with self.assertRaises(cancelled) as caught:
                    plan.fails(Path.home(), f"sleep 60 & echo $!; {leader}", env)
                if sig == signal.SIGTERM:
                    self.assertEqual(caught.exception.code, 128 + sig)
                with self.assertRaises(ChildProcessError):
                    os.waitpid(shell.pid, os.WNOHANG)
                self.assertTrue(select.select([child], [], [], 5)[0], "sleep survived cancellation")
        finally:
            if shell is not None:
                shell.kill()
                shell.wait()
            if child is not None:
                with suppress(ProcessLookupError):
                    signal.pidfd_send_signal(child, signal.SIGKILL)
                with suppress(ChildProcessError):  # Bash may have reaped it.
                    os.waitid(os.P_PIDFD, child, os.WEXITED)
                os.close(child)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        PlanCheckSpawn().probe(signal.Signals[sys.argv[2]], sys.argv[3])
    else:
        unittest.main()
