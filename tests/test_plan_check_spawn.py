"""Interrupting a check, or killing its ak, must leave neither Bash nor its background job behind."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import ctypes
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, plan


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


def children():
    return set(Path("/proc/thread-self/children").read_text().split())


class PlanCheckSpawn(unittest.TestCase):
    def test_a_check_ends_with_an_ak_killed_outright(self):
        with tempfile.TemporaryDirectory() as home:
            os.mkfifo(said := Path(home) / "pid")
            heard = os.open(said, os.O_RDWR)    # so that neither end waits for the other
            self.addCleanup(os.close, heard)
            ak = subprocess.Popen([sys.executable, __file__, "--held"],
                                  env={"HOME": home, "PATH": os.defpath})
            self.addCleanup(ak.wait)
            self.addCleanup(ak.kill)
            self.assertTrue(select.select([heard], [], [], 30)[0], "the check did not start")
            check = os.pidfd_open(int(os.read(heard, 20)))
            self.addCleanup(os.close, check)
            ak.kill()
            ended = select.select([check], [], [], 5)[0]
            if not ended:
                signal.pidfd_send_signal(check, signal.SIGKILL)
            self.assertTrue(ended, "the check outlived the ak that ran it")

    def test_check_needs_child_status(self):
        with tempfile.TemporaryDirectory() as home:
            subprocess.run([sys.executable, __file__, "--child-status"],
                           env={"HOME": home, "PATH": os.defpath}, check=True, timeout=30)

    def child_status(self):
        def reap(*_):
            with suppress(ChildProcessError):
                os.waitpid(-1, os.WNOHANG)

        tree = Path.home()
        cmd = "touch ran; exit 29"

        def refused():
            with self.assertRaises(config.Error):
                plan.fails(tree, cmd, {})
            self.assertFalse((tree / "ran").exists())
            self.assertIs(signal.getsignal(signal.SIGCHLD), handler)

        with ThreadPoolExecutor(1) as pool:
            for handler in (signal.SIG_IGN, reap):
                signal.signal(signal.SIGCHLD, handler)
                refused()
                pool.submit(refused).result()
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        self.assertTrue(plan.fails(tree, cmd, {}))
        self.assertTrue((tree / "ran").exists())

    def test_ctrl_c_inside_sigterm_does_not_resume_the_wait(self):
        previous = signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        resumed = False

        def wait(_pid, _flags):
            nonlocal resumed
            signal.raise_signal(signal.SIGTERM)
            resumed = True

        with (patch.object(subprocess, "Popen") as popen, patch.object(os, "killpg") as kill,
              patch.object(os, "waitpid", wait)):
            proc = popen.return_value
            with self.assertRaises(KeyboardInterrupt):
                plan.fails(Path.home(), "sleep 60", {})
            self.assertFalse(resumed)
            kill.assert_called_once_with(proc.pid, signal.SIGKILL)

    def test_interrupted_setup_closes_the_verdict_descriptor(self):
        create = os.memfd_create
        opened = []

        def interrupt(name):
            fd = create(name)
            opened.append(fd)
            if name == "plan-verdict":
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            return fd

        with (tempfile.TemporaryDirectory() as home, patch.object(os, "memfd_create", interrupt),
              self.assertRaises(KeyboardInterrupt)):
            plan.fails(Path(home), "true", {})
        for fd in opened:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_interrupted_check(self):
        subreaper()  # Adopt the group if the probe itself times out.
        existing = children()
        for sig in (signal.SIGINT, signal.SIGTERM):
            for leader in ("exit", "wait", "repeat", "cleanup", "final", "queue"):
                with self.subTest(signal=sig.name, leader=leader), tempfile.TemporaryDirectory() as home:
                    try:
                        subprocess.run([sys.executable, __file__, "--probe", sig.name, leader],
                                       env={"HOME": home, "PATH": os.defpath}, check=True, timeout=30)
                    except BaseException:
                        # The probe can die before Bash executes even its first command.
                        # Reaping Bash can in turn leave its sleep in our child list.
                        while adopted := children() - existing:
                            for child in adopted:
                                # /proc may show an outer PID namespace.
                                status = Path("/proc", child, "status").read_bytes()
                                pid = int(re.search(rb"(?m)^NSpid:.*\t(\d+)$", status)[1])
                                os.kill(pid, signal.SIGKILL)
                                os.waitpid(pid, 0)
                        raise

    def probe(self, sig, leader):
        subreaper()
        real_popen = subprocess.Popen
        killpg = os.killpg
        release = threading.Event()
        shell = child = None
        end = "exit" if leader in ("exit", "final", "queue") else "wait"

        def interrupt(args, **kw):
            nonlocal shell, child
            pid = Path.home() / "pid"
            os.mkfifo(pid)
            shell = real_popen(args, **kw)
            child = os.pidfd_open(int(pid.read_text()))
            if leader == "queue":
                self.assertEqual(shell.wait(), 0)
            elif end == "exit":
                os.waitid(os.P_PID, shell.pid, os.WEXITED | os.WNOWAIT)
            else:
                self.assertIsNone(shell.poll())
            self.assertFalse(select.select([child], [], [], 0)[0])
            if leader != "final":
                signal.pthread_kill(threading.main_thread().ident, sig)
            if leader == "repeat":
                self.assertTrue(release.wait(10))
            return shell

        # Interrupt the caller's first attempt to wait out the cancelled spawn.
        def interrupt_again(method):
            def call(*args, **kw):
                if shell is None or release.is_set():
                    return method(*args, **kw)
                if leader == "queue":
                    release.set()
                    # Deliver both cancellations before cleanup reaches the worker.
                    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
                    try:
                        signal.raise_signal(signal.SIGINT)
                        signal.raise_signal(signal.SIGTERM)
                    finally:
                        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                elif leader == "repeat":
                    try:
                        signal.raise_signal(signal.SIGINT)
                    finally:
                        release.set()
                return method(*args, **kw)
            return call

        def interrupt_cleanup(group, signum):
            if leader == "final":
                self.assertEqual(shell.returncode, 0)
                signal.raise_signal(sig)
            killpg(group, signum)
            if leader == "cleanup" and not release.is_set():
                os.waitid(os.P_PID, shell.pid, os.WEXITED | os.WNOWAIT)
                release.set()
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)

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
                  patch.object(os, "killpg", interrupt_cleanup),
                  patch.object(subprocess, "Popen", interrupt)):
                previous = signal.getsignal(signal.SIGINT)
                with self.assertRaises(cancelled) as caught:
                    plan.fails(Path.home(), f"sleep 60 & echo $! > pid; {end}", env)
                self.assertIs(signal.getsignal(signal.SIGINT), previous)
                if sig == signal.SIGTERM:
                    self.assertEqual(caught.exception.code, 128 + sig)
                if leader in ("repeat", "cleanup", "queue"):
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
    if sys.argv[1:2] == ["--child-status"]:
        PlanCheckSpawn().child_status()
    elif sys.argv[1:2] == ["--held"]:
        plan.fails(Path.home(), "echo $$ > pid; exec sleep 60", {})
    elif sys.argv[1:2] == ["--probe"]:
        PlanCheckSpawn().probe(signal.Signals[sys.argv[2]], sys.argv[3])
    else:
        unittest.main()
