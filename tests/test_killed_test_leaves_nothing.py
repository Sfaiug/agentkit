"""A test killed before its cleanup leaves nothing running.

`Home.close()` ends the tmux servers a test started in its Home and removes it.  A test killed
before then, by a timeout's SIGKILL or a memory cap, leaves that to the Home's reaper, which
wakes as the test's end of their pipe closes: not before, though a helper the test forked
outlives it, and not too late to act, though the test's checkout is gone; a runner reading the
test's output to its end still reaches it.
"""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from fixtures.akbin import REAL_TMUX, REPO, STUCK, Home, _clear, _proc

# A test's process, run from its checkout with its stdin closed: it makes a Home with a server
# and a pane, forks a helper that outlives it, says so and waits to be killed.
MAKER = """import json, os, signal, sys, time
sys.path.insert(0, sys.argv[1])
from test_killed_test_leaves_nothing import started
os.close(0)
home, pids = started()
helper = os.fork()
if not helper:
    os.closerange(0, 3)
    time.sleep(600)
    os._exit(0)
os.setpgid(helper, helper)
print(json.dumps([str(home.root), str(home.tmux_dir), helper, *pids]), flush=True)
signal.pause()
"""


def started():
    """A Home with a tmux server and a pane in it, and the pids of both."""
    home = Home()
    home.tmux("new-session", "-d", "-s", "acme", "sleep 600")
    pids = home.tmux("display-message", "-p", "#{pid} #{pane_pid}").out.split()
    return home, [*map(int, pids)]


def running(*paths):
    """Processes whose command line or environment names one of `paths`: what a Home there
    started, and its reaper.  Processes caught in an exec are read again till it ends, for
    `STUCK` seconds in all."""
    marks = [str(path).encode() for path in paths]
    found, entries, deadline = set(), Path("/proc").glob("[0-9]*"), time.monotonic() + STUCK
    while True:
        execing = []
        for entry in entries:
            try:
                env = _proc(entry, "environ")
                cmd = _proc(entry, "cmdline")
            except OSError:      # gone meanwhile, or not ours to read
                continue
            if any(mark in (cmd or b"") + (env or b"") for mark in marks):
                found.add(int(entry.name))
            elif env is None or cmd is None:
                execing.append(entry)
        if not execing or time.monotonic() >= deadline:
            return found
        entries = execing
        time.sleep(0.001)


def holding(pids, *pipes):
    """Those of `pids` holding one of `pipes` open."""
    names = {f"pipe:[{os.fstat(pipe.fileno()).st_ino}]" for pipe in pipes}
    found = set()
    for pid in pids:
        try:
            if names & {os.readlink(fd) for fd in Path(f"/proc/{pid}/fd").iterdir()}:
                found.add(pid)
        except OSError:      # gone meanwhile
            continue
    return found


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
@unittest.skipUnless(Path("/proc/self/environ").exists(), "no /proc to read processes from")
class KilledTest(unittest.TestCase):
    def test_a_test_killed_leaves_no_server_pane_or_home(self):
        checkout = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, checkout, ignore_errors=True)
        for path in (REPO / "config.default.toml", TESTS / "fixtures" / "akbin.py",
                     Path(__file__).resolve()):
            copy = checkout / path.relative_to(REPO)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, copy)
        maker = subprocess.Popen([sys.executable, "-c", MAKER, str(checkout / "tests")],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 cwd=checkout, start_new_session=True)
        line = maker.stdout.readline()
        if not line:
            self.fail(maker.communicate(timeout=60)[1])
        root, tmux_dir, helper, *pids = json.loads(line)
        self.addCleanup(os.kill, helper, signal.SIGKILL)
        # what a failing reaper left
        self.addCleanup(_clear, root, tmux_dir, Path(root) / "home")
        self.assertLessEqual({*pids}, running(root, tmux_dir))
        # a runner reads a test's output to its end
        self.assertEqual(holding(running(root, tmux_dir), maker.stdout, maker.stderr), set())
        shutil.rmtree(checkout)
        os.killpg(maker.pid, signal.SIGKILL)       # as a timeout kills a test, its group too
        maker.communicate(timeout=60)
        deadline = time.monotonic() + 60
        while (running(root, tmux_dir) or Path(root).exists() or Path(tmux_dir).exists()) \
                and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(running(root, tmux_dir), set())
        self.assertFalse(Path(root).exists())
        self.assertFalse(Path(tmux_dir).exists())

    def test_a_home_closed_ends_what_it_started_as_it_returns(self):
        home, pids = started()
        self.addCleanup(home.close)
        self.assertLessEqual({*pids}, running(home.root, home.tmux_dir))
        home.close()
        self.assertEqual(running(home.root, home.tmux_dir), set())
        self.assertFalse(home.root.exists())
        self.assertFalse(home.tmux_dir.exists())

    def test_running_waits_out_processes_caught_in_an_exec(self):
        from fixtures.clock import Clock

        class Exec:
            def __init__(self, pid, **reads):
                self.name, self.reads = str(pid), reads

            def __truediv__(self, field):
                reads = self.reads[field]
                return SimpleNamespace(
                    read_bytes=lambda: reads.pop(0) if len(reads) > 1 else reads[0])

        fields = [b"1"] * 50
        fields[23:25] = [b"0", b"0"]      # exec in progress: code not placed yet
        execing = b"7 (sh) " + b" ".join(fields)
        entries = [
            Exec(6, cmdline=[b""], environ=[b""], stat=[execing]),        # stuck exec
            Exec(7, cmdline=[b"sh\0"], environ=[b"", b"", b"HOME=/tmp/h/home\0"], stat=[execing]),
            Exec(8, cmdline=[b"", b"", b"/bin/sh\0/tmp/h\0"], environ=[b"PATH=/bin\0"],
                 stat=[execing]),
            # cmdline already names the Home while environ stays empty mid-exec
            Exec(9, cmdline=[b"python3\0/tmp/h\0"], environ=[b""], stat=[execing]),
        ]
        slept = []
        clock = Clock(slept.append)
        clock.monotonic = lambda: len(slept)
        with patch.object(Path, "glob", return_value=entries), \
                patch.object(sys.modules[__name__], "time", clock):
            self.assertEqual(running("/tmp/h"), {7, 8, 9})


if __name__ == "__main__":
    unittest.main()
