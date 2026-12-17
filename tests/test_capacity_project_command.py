"""A cancelled project read ends Git and its filter, but success leaves background work alone."""

import errno
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import orch
from fixtures.akbin import Home
from fixtures.gitrig import Rig

# Both filter and child hold the lock. The child needs no Git pipes to stay alive.
CLEAN = """#!/usr/bin/env python3
import fcntl, os, signal, sys, time
from pathlib import Path
signal.alarm(30)
lock = open("running", "a")
fcntl.flock(lock, fcntl.LOCK_EX)
if not os.fork():
    signal.alarm(30)
    for fd in range(3):
        os.close(fd)
    while not Path("release").exists():
        time.sleep(0.01)
    Path("finished").touch()
    os._exit(0)
Path("ready").touch()
if os.environ["MODE"] == "wait":
    os.wait()
if os.environ["MODE"] == "fail":
    sys.exit(1)
sys.stdout.buffer.write(sys.stdin.buffer.read())
"""


def await_condition(check):
    end = time.monotonic() + 5
    while not check():
        if time.monotonic() >= end:
            raise AssertionError(f"still waiting for {check}")
        time.sleep(0.01)


class ProjectCommand(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        files = {".gitattributes": "*.txt filter=check\n", "a file.txt": "old\n"}
        repo = Rig(self.home, "with spaces", files=files)
        self.tree = repo.path
        self.state = {"worktree": str(self.tree), "base_sha": repo.head()}
        self.home.fake("check", CLEAN)
        repo.git("config", "filter.check.clean", "check")
        repo.git("config", "filter.check.required", "true")
        (self.tree / "a file.txt").write_text("new content\n")
        self.enterContext(patch.dict(os.environ, self.home.env, clear=True))

    def running(self):
        with (self.tree / "running").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def read(self, mode, interrupt=False):
        os.environ["MODE"] = mode
        ready = self.tree / "ready"
        popen = subprocess.Popen
        comparisons, leaders, commands = [], [], set()
        communicate, wait = popen._communicate, popen._wait
        clock = self.enterContext(patch.object(orch, "time"))
        clock.monotonic.return_value = 0

        def launch(argv, **kw):
            proc = popen(argv, **kw)
            commands.add(argv[0])
            if argv[0] == "/bin/sh":
                leaders.append(proc)
            return proc

        def observe_wait(proc, *args, **kw):
            if interrupt and proc in comparisons:
                self.assertTrue(leaders[-1].stdin.closed, "waiting before cancellation")
            return wait(proc, *args, **kw)

        def observe(proc, data, end, timeout):
            if "-G^" in proc.args:
                comparisons.append(proc)
                if mode == "wait":
                    await_condition(ready.exists)
                    if interrupt:
                        signal.raise_signal(signal.SIGINT)
                    return communicate(proc, data, time.monotonic(), 0)
                if mode == "late":
                    result = communicate(proc, data, end, timeout)
                    clock.monotonic.return_value = 10
                    return result
            return communicate(proc, data, end, timeout)

        try:
            with (patch.object(popen, "_communicate", observe),
                  patch.object(popen, "_wait", observe_wait),
                  patch.object(subprocess, "Popen", launch)):
                if interrupt:
                    with self.assertRaises(KeyboardInterrupt):
                        orch.changed_files(self.state, self.home.path)
                else:
                    paths = orch.changed_files(self.state, self.home.path)
                    self.assertEqual(paths, [] if mode in ("wait", "late") else ["a file.txt"])
            if signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL:
                self.assertEqual(commands, {"/bin/sh", "git"})
                self.assertEqual(len(comparisons), 1)
                self.assertIsNotNone(comparisons[0].returncode)
            await_condition(ready.exists)
            if mode == "success":
                self.assertTrue(self.running())
            else:
                await_condition(lambda: not self.running())
        finally:
            (self.tree / "release").touch()
            for proc in comparisons:
                proc.wait(timeout=5)
            await_condition(lambda: not self.running())
        self.assertEqual((self.tree / "finished").exists(), mode == "success")

    def test_deadline(self):
        self.read("wait")

    def test_successful_output_arriving_at_the_deadline_is_cancelled(self):
        self.read("late")

    def test_interruption(self):
        self.read("wait", interrupt=True)

    def test_failed_comparison_keeps_the_raw_path(self):
        self.read("fail")

    def test_success(self):
        self.read("success")

    def set_sigchld(self, disposition):
        old = signal.signal(signal.SIGCHLD, disposition)
        self.addCleanup(signal.signal, signal.SIGCHLD, old)

    def test_failure_even_when_the_parent_auto_reaps(self):
        self.set_sigchld(signal.SIG_IGN)
        self.read("fail")
        self.assertEqual(signal.getsignal(signal.SIGCHLD), signal.SIG_IGN)

    def test_actual_environment_and_arguments_in_both_signal_modes(self):
        self.home.fake("git", f"""#!{sys.executable}
import os, sys
print(repr((sorted(os.environb.items()), os.fsencode(sys.argv[1]), sys.stdin.buffer.read())))
""")
        os.environb[b"a.b"] = b"v=\xff"
        arg = b"file \xfe"
        for disposition in (signal.SIG_DFL, signal.SIG_IGN):
            with self.subTest(disposition):
                self.set_sigchld(disposition)
                expected = sorted(os.environb.items()), arg, b""
                actual = orch._project_git(["git", os.fsdecode(arg)], os.environ,
                                           time.monotonic() + 10)
                self.assertEqual(actual.decode().strip(), repr(expected))

    def test_failed_exec_in_both_signal_modes(self):
        for disposition in (signal.SIG_DFL, signal.SIG_IGN):
            self.set_sigchld(disposition)
            for argv, error in [([self.home.path / "missing"], errno.ENOENT),
                                (["git", "x" * os.sysconf("SC_ARG_MAX")], errno.E2BIG)]:
                with self.subTest(disposition=disposition, error=error):
                    with self.assertRaises(OSError) as caught:
                        orch._project_git(argv, os.environ, time.monotonic() + 10)
                    self.assertEqual(caught.exception.errno, error)


if __name__ == "__main__":
    unittest.main()
