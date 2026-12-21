"""Canceling a cleanup supervisor stops and reaps its own writers without a report."""

from contextlib import suppress
import ctypes
import os
from pathlib import Path
import select
import shlex
import signal
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cleanup_reaping import CleanupReaping  # noqa: E402

CANCEL = signal.SIGUSR1


class CleanupCancel(CleanupReaping):
    def setUp(self):
        super().setUp()
        # Adopt any writer left behind on failure so teardown cleans only this test's children.
        self.assertEqual(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0), 0)

    def sync_pipes(self):
        pipes = {}
        for name in ("sync_ready", "sync_go"):
            os.mkfifo(self.root / name)
            fd = os.open(self.root / name, os.O_RDWR)
            self.addCleanup(os.close, fd)
            pipes[name] = fd
        self.addCleanup(os.write, pipes["sync_go"], b"go\n")
        return pipes["sync_ready"], pipes["sync_go"]

    def reap_child(self, pid):
        pidfd = os.pidfd_open(pid)
        self.addCleanup(os.close, pidfd)

        def clean():
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            if not select.select([pidfd], [], [], 0)[0]:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            with suppress(ChildProcessError):
                os.waitpid(pid, 0)

        self.addCleanup(clean)
        return pidfd

    def wait_sync(self, fd):
        readable = select.select([fd, self.report], [], [], 10)[0]
        if self.report in readable:
            self.fail(f"early report or EOF: {os.read(self.report, 1024)!r}, {self.log.read_bytes()!r}")
        self.assertIn(fd, readable)
        return os.read(fd, 100).decode().strip()

    def assert_cancelled(self, *children):
        code = self.proc.wait(15)
        for pid, pidfd in children:
            self.assertTrue(select.select([pidfd], [], [], 0)[0], f"child {pid} still alive")
            self.assertRaises(ProcessLookupError, os.kill, pid, 0)
        self.assertEqual(code, 128 + CANCEL, self.log.read_bytes())
        self.assertEqual(os.read(self.report, 1024), b"")
        self.assertIsNone(self.service.poll())

    def test_cancel_after_shell_exit(self):
        pid = self.writer(0, 30)
        pidfd = self.reap_child(pid)
        self.proc.send_signal(CANCEL)
        self.assert_cancelled((pid, pidfd))
        self.assertFalse((self.root / "finished").exists())

    def test_cancel_before_shell_launch(self):
        sync_ready, sync_go = self.sync_pipes()
        hook = """
import ctypes, pathlib, runpy, subprocess, sys
cdll = ctypes.CDLL
popen = subprocess.Popen
def pause(*args):
    ctypes.CDLL = cdll
    lib = cdll(*args)
    with open('sync_ready', 'w') as f:
        print('ready', file=f)
    with open('sync_go') as f:
        f.readline()
    return lib
def track(*args, **kw):
    pathlib.Path('launched').write_text('yes\\n')
    return popen(*args, **kw)
ctypes.CDLL = pause
subprocess.Popen = track
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start(f"env -i setsid {shlex.quote(sys.executable)} writer.py $$ & exit 0",
                   30, python=("-c", hook))
        self.assertEqual(self.wait_sync(sync_ready), "ready")
        self.proc.send_signal(CANCEL)
        os.write(sync_go, b"go\n")
        self.assert_cancelled()
        self.assertFalse((self.root / "launched").exists())
        self.assertFalse(select.select([self.ready], [], [], 0)[0])
        self.assertFalse((self.root / "finished").exists())

    def test_cancel_pending_before_startup(self):
        hook = """
import os, pathlib, runpy, signal, subprocess, sys
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
os.kill(os.getpid(), signal.SIGUSR1)
popen = subprocess.Popen
def track(*args, **kw):
    pathlib.Path('launched').write_text('yes\\n')
    return popen(*args, **kw)
subprocess.Popen = track
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start("echo ran > finished", 30, python=("-c", hook))
        self.assert_cancelled()
        self.assertFalse((self.root / "launched").exists())
        self.assertFalse((self.root / "finished").exists())

    def test_cancel_while_shell_starts(self):
        sync_ready, sync_go = self.sync_pipes()
        hook = """
import runpy, subprocess, sys
popen = subprocess.Popen
def pause(*args, **kw):
    proc = popen(*args, **kw)
    with open('sync_ready', 'w') as f:
        print(proc.pid, file=f)
    with open('sync_go') as f:
        f.readline()
    return proc
subprocess.Popen = pause
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start(f"env -i setsid {shlex.quote(sys.executable)} writer.py $$ & exit 0",
                   30, python=("-c", hook))
        shell_pid = int(self.wait_sync(sync_ready))
        shell_fd = self.reap_child(shell_pid)
        writer_pid, parent = self.started()
        self.assertEqual(parent, self.proc.pid)
        writer_fd = self.reap_child(writer_pid)
        self.proc.send_signal(CANCEL)
        os.write(sync_go, b"go\n")
        self.assert_cancelled((writer_pid, writer_fd), (shell_pid, shell_fd))
        self.assertFalse((self.root / "finished").exists())

    def test_cancel_while_shell_running(self):
        self.start("bash -c 'echo $$ $PPID > ready; read line < release' & wait", 30)
        child, shell = self.started()
        child_fd = self.reap_child(child)
        shell_fd = self.reap_child(shell)
        self.proc.send_signal(CANCEL)
        self.assert_cancelled((shell, shell_fd), (child, child_fd))

    def test_cancel_before_report_publication(self):
        sync_ready, sync_go = self.sync_pipes()
        hook = """
import json, runpy, sys
dumps = json.dumps
def pause(*args, **kw):
    with open('sync_ready', 'w') as f:
        print('ready', file=f)
    with open('sync_go') as f:
        f.readline()
    return dumps(*args, **kw)
json.dumps = pause
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start("exit 0", 30, python=("-c", hook))
        self.assertEqual(self.wait_sync(sync_ready), "ready")
        self.assertFalse(select.select([self.report], [], [], 0)[0])
        self.proc.send_signal(CANCEL)
        os.write(sync_go, b"go\n")
        self.assertEqual(self.proc.wait(15), -CANCEL, self.log.read_bytes())
        self.assertEqual(os.read(self.report, 1024), b"")
        self.assertIsNone(self.service.poll())

    def test_bash_keeps_default_signals(self):
        hook = """
import runpy, signal, sys
signal.signal(signal.SIGUSR1, signal.SIG_IGN)
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start("grep -qx $'SigBlk:\\t0000000000000000' /proc/self/status && kill -USR1 $$",
                   python=("-c", hook))
        self.result(-CANCEL)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CleanupCancel(n)
                              for n in loader.getTestCaseNames(CleanupCancel)
                              if n in vars(CleanupCancel))


if __name__ == "__main__":
    unittest.main(verbosity=2)
