"""An interrupt inside Popen must leave neither Bash nor its background job behind."""

from concurrent.futures import ThreadPoolExecutor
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


def subreaper():
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise RuntimeError("could not adopt the check's children")


def stop_group(group):
    with suppress(ChildProcessError):
        # Only signal a group that still holds one of our children.
        os.waitid(os.P_PGID, group, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        with suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)
        while True:
            os.waitpid(-group, 0)


class PlanCheckSpawn(unittest.TestCase):
    def test_interrupted_spawn(self):
        subreaper()  # Adopt the group if the probe itself times out.
        for sig in (signal.SIGINT, signal.SIGTERM):
            for leader in ("exit", "wait", "repeat"):
                with self.subTest(signal=sig.name, leader=leader), tempfile.TemporaryDirectory() as home:
                    try:
                        subprocess.run([sys.executable, __file__, "--probe", sig.name, leader],
                                       env={"HOME": home, "PATH": os.defpath}, check=True, timeout=30)
                    finally:
                        group = Path(home) / "group"
                        if group.exists():
                            stop_group(int(group.read_text()))

    def probe(self, sig, leader):
        subreaper()
        real_popen = subprocess.Popen
        release = threading.Event()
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
            if leader == "repeat":
                self.assertTrue(release.wait(10))
            return shell

        # Interrupt the caller's first attempt to wait out the cancelled spawn.
        def interrupt_again(method):
            def call(*args, **kw):
                if leader == "repeat" and shell is not None and not release.is_set():
                    try:
                        signal.raise_signal(signal.SIGINT)
                    finally:
                        release.set()
                return method(*args, **kw)
            return call

        # Enter the plan's SIGTERM handler without needing a Git remote.
        git = subprocess.CompletedProcess([], 0, stdout="main")
        cancelled = KeyboardInterrupt if sig == signal.SIGINT else SystemExit
        try:
            with (patch.object(plan.gitcall, "no_auto_gc"),
                  patch.object(subprocess, "run", return_value=git),
                  plan.default_branch(Path.home()) as (_, env, _),
                  patch.object(plan, "CHECK_LIMIT", 5),
                  patch.object(threading.Thread, "join", interrupt_again(threading.Thread.join)),
                  patch.object(ThreadPoolExecutor, "submit", interrupt_again(ThreadPoolExecutor.submit)),
                  patch.object(subprocess, "Popen", interrupt)):
                with self.assertRaises(cancelled) as caught:
                    end = "exit" if leader == "exit" else "wait"
                    plan.fails(Path.home(), f"echo $$ > group; sleep 60 & echo $!; {end}", env)
                if sig == signal.SIGTERM:
                    self.assertEqual(caught.exception.code, 128 + sig)
                if leader == "repeat":
                    self.assertTrue(release.is_set())
                with self.assertRaises(ChildProcessError):
                    os.waitpid(shell.pid, os.WNOHANG)
                self.assertTrue(select.select([child], [], [], 5)[0], "sleep survived cancellation")
        finally:
            release.set()
            if shell is not None:
                stop_group(shell.pid)
                shell.wait()
            if child is not None:
                os.close(child)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--probe"]:
        PlanCheckSpawn().probe(signal.Signals[sys.argv[2]], sys.argv[3])
    else:
        unittest.main()
