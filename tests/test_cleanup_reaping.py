"""A cleanup owns its detached writers, even after bash exits."""

import ctypes
import json
import os
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest

RUNNER = Path(__file__).resolve().parents[1] / "agentkit/cleanup_children.py"

WRITER = r"""
import ctypes, os, sys, threading
from pathlib import Path

def write():
    shell = int(sys.argv[1])
    while os.getppid() == shell or b'State:\tZ' not in Path('/proc/self/status').read_bytes():
        os.sched_yield()
    with open('ready', 'w') as f:
        print(os.getpid(), os.getppid(), file=f)
    with open('release') as f:
        f.readline()
    Path('finished').write_text('done\n')
    os._exit(0)

for fd in (0, 1, 2):
    os.close(fd)
libc = ctypes.CDLL(None)
libc.prctl(15, b'writer ) \xff', 0, 0, 0)
threading.Thread(target=write).start()
libc.pthread_exit(None)  # A zombie leader with a live writer thread.
"""


def inherited_signals():
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGCHLD})


class CleanupReaping(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "writer.py").write_text(WRITER)
        for name in ("ready", "release"):
            os.mkfifo(self.root / name)
        self.ready = os.open(self.root / "ready", os.O_RDWR)
        self.release = os.open(self.root / "release", os.O_RDWR)
        self.addCleanup(os.close, self.ready)
        self.addCleanup(os.close, self.release)
        self.service = subprocess.Popen(["cat"], stdin=subprocess.PIPE)
        self.addCleanup(self.service.wait)
        self.addCleanup(self.service.stdin.close)

    def start(self, command, budget=30, env=b"LANG=C\0LC_CTYPE=C\0VALUE=a=\xff\0", python=()):
        self.report, write = os.pipe()
        self.addCleanup(os.close, self.report)
        self.log = self.root / "log"
        self.deadline = time.monotonic() + budget
        with os.fdopen(write, "wb"), self.log.open("wb") as log:
            self.proc = subprocess.Popen(
                [sys.executable, *python, RUNNER, command.replace("@fd", str(write)),
                 str(self.deadline), str(write)],
                cwd=self.root, pass_fds=(write,), preexec_fn=inherited_signals,
                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                env={"LANG": "C"})
        self.addCleanup(self.proc.wait)
        self.addCleanup(self.proc.kill)
        self.addCleanup(os.write, self.release, b"go\n")
        with self.proc.stdin as stream:
            stream.write(env)

    def started(self):
        readable = select.select([self.ready, self.report], [], [], 10)[0]
        if self.report in readable:
            self.fail(f"early report or EOF: {os.read(self.report, 1024)!r}, {self.log.read_bytes()!r}")
        self.assertIn(self.ready, readable)
        return list(map(int, os.read(self.ready, 100).split()))

    def result(self, code, timed_out=False):
        self.assertEqual(self.proc.wait(15), 0, self.log.read_bytes())
        self.assertEqual(json.loads(os.read(self.report, 1024)),
                         {"returncode": code, "timed_out": timed_out})
        self.assertIsNone(self.service.poll())

    def writer(self, code, budget):
        self.start(f'env -i setsid {shlex.quote(sys.executable)} writer.py $$ & exit {code}', budget)
        pid, parent = self.started()
        self.assertEqual(parent, self.proc.pid)
        self.assertFalse(select.select([self.report], [], [], 0)[0])
        return pid

    def test_detached_writer_finishes_after_nonzero_exit(self):
        pid = self.writer(23, 30)
        os.write(self.release, b"go\n")
        self.result(23)
        self.assertEqual((self.root / "finished").read_text(), "done\n")
        self.assertRaises(ProcessLookupError, os.kill, pid, 0)

    def test_writer_outlives_successful_shell_until_deadline(self):
        pid = self.writer(0, 2)
        self.result(0, timed_out=True)
        self.assertRaises(ProcessLookupError, os.kill, pid, 0)
        self.assertFalse((self.root / "finished").exists())

    def test_writer_exits_after_deadline_before_supervisor_resumes(self):
        pid = self.writer(0, 2)
        self.proc.send_signal(signal.SIGSTOP)
        self.assertTrue(os.WIFSTOPPED(os.waitpid(self.proc.pid, os.WUNTRACED)[1]))
        with os.fdopen(os.pidfd_open(pid), "rb") as writer:
            remaining = max(0, self.deadline - time.monotonic())
            self.assertFalse(select.select([writer], [], [], remaining)[0])
            os.write(self.release, b"go\n")
            self.assertTrue(select.select([writer], [], [], 10)[0])
        self.proc.send_signal(signal.SIGCONT)
        self.result(0, timed_out=True)
        self.assertRaises(ProcessLookupError, os.kill, pid, 0)

    def test_delay_after_reaping_proof_is_not_a_timeout(self):
        delay = """
import os, runpy, sys, time
waitpid = os.waitpid
def wait(*args):
    try:
        return waitpid(*args)
    except ChildProcessError:
        time.monotonic = lambda: float('inf')
        raise
os.waitpid = wait
runpy.run_path(sys.argv.pop(1), run_name='__main__')
"""
        self.start("setsid bash -c 'echo done > finished' & exit 0", python=("-c", delay))
        self.result(0)
        self.assertEqual((self.root / "finished").read_text(), "done\n")

    def test_shell_itself_times_out(self):
        self.start("bash -c 'echo $$ $PPID > ready; read line < release' & wait", 2)
        child, shell = self.started()
        self.result(-signal.SIGKILL, timed_out=True)
        for pid in (shell, child):
            self.assertRaises(ProcessLookupError, os.kill, pid, 0)

    def test_service_visible_environment_exact_and_only_logs_inherited(self):
        self.start(f'kill -0 {self.service.pid} && [[ ! -e /proc/self/fd/@fd ]] && '
                   '! read line && echo "$LC_CTYPE $VALUE" && echo log >&2')
        self.result(0)
        self.assertEqual(self.log.read_bytes(), b"C a=\xff\nlog\n")

    def test_failure_to_start_bash_is_no_proof(self):
        self.start("exit 0", env=b"PATH=/dev/null\0")
        self.assertNotEqual(self.proc.wait(10), 0)
        self.assertEqual(os.read(self.report, 1024), b"")

    def test_interruption_is_no_proof(self):
        # Adopt the writer ourselves when its supervisor is interrupted.
        self.assertEqual(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0), 0)
        pid = self.writer(0, 30)
        self.proc.terminate()
        self.assertNotEqual(self.proc.wait(10), 0)
        os.write(self.release, b"go\n")
        os.waitpid(pid, 0)
        self.assertEqual(os.read(self.report, 1024), b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
