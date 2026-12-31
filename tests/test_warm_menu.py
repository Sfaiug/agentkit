"""A warm server (`agentkit/warm.py`) leaves once an install is newer than its code, for the one
it starts.  Its HOME is its own, with a tmux with no server up and an invented socket; each server
is stopped by taking its socket away.  Nothing waits on the clock: each server is warm.py with no
deadline on its handshake (`UNHURRIED`), so a busy host only slows one, and the landing's silence
watch ends a hung one and names it.
"""

import fcntl
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import menu, warm

# `python warm.py serve` with no WAIT: a host that descheduled a client past it would have a
# healthy server let it go
UNHURRIED = """import os, runpy, sys
del sys.argv[0]                 # as `python warm.py` has them
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[0]))))
from agentkit import warm
warm.WAIT = None
runpy.run_path(sys.argv[0], run_name="__main__")   # its server is the module above
"""


class Home:
    """A HOME of its own, stamped as an install's or not, and the servers that came up in it."""

    def __init__(self, case, stamped=True, repo=REPO):
        home = tempfile.TemporaryDirectory(prefix="warm-")
        case.addCleanup(home.cleanup)
        self.case, self.root, self.started = case, Path(home.name), []
        self.warm = repo / "agentkit" / "warm.py"
        self.state = self.root / ".agentkit" / "state"
        self.state.mkdir(parents=True)
        tmux = self.root / "bin" / "tmux"
        tmux.parent.mkdir()
        self.hold = self.root / "hold"               # while it is there, no read lands
        tmux.write_text('#!/bin/sh\nwhile [ -e "$HOME/hold" ]; do sleep 0.05; done\n'
                        "echo 'no server running on acme-warm' >&2\nexit 1\n")
        tmux.chmod(0o755)
        self.stamp = self.state / "installed-at"     # what an install leaves, and when
        if stamped:
            self.stamp.write_text(str(time.time()))
        self.env = {"HOME": str(self.root), "PATH": f"{tmux.parent}{os.pathsep}{os.defpath}",
                    "AGENTKIT_TMUX_SOCKET": "acme-warm", "TERM": "xterm-256color",
                    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"}
        name = warm.place(str(repo))[1]
        self.socket, self.lock = self.state / f"{name}.sock", self.state / f"{name}.lock"
        case.addCleanup(self.stop)

    def serve(self):
        self.started.append(subprocess.Popen([sys.executable, "-c", UNHURRIED, str(self.warm),
                                              "serve"],
                                             env=self.env,
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, start_new_session=True))
        self.up()
        return self.started[-1]

    def up(self):
        """Once a server here answers: its socket is there from its bind, refusing until it
        listens, and a menu it refuses goes cold.  By its name in STATE, as warm.py reaches it:
        a long TMPDIR puts its path past AF_UNIX's 108 bytes."""
        here = os.open(".", os.O_RDONLY)
        os.chdir(self.state)
        try:
            while True:
                with socket.socket(socket.AF_UNIX) as probe:
                    try:
                        probe.connect(self.socket.name)
                        return
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(0.02)
        finally:
            os.fchdir(here)
            os.close(here)

    def stop(self):
        """Every server here gone: each leaves once its socket is not there."""
        while True:
            self.socket.unlink(missing_ok=True)
            try:
                with open(self.lock, "a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.05)
        for server in self.started:
            server.wait()


class Served(unittest.TestCase):
    def test_a_server_whose_install_moved_leaves_for_one_on_the_new_code(self):
        home = Home(self)
        server = home.serve()
        home.stamp.write_text(str(time.time()))
        self.assertEqual(server.wait(), 0)
        home.up()                               # the one it started

    def test_the_server_after_an_install_answers_with_the_last_read_before_it(self):
        home = Home(self)
        server = home.serve()
        with patch.dict(os.environ, home.env, clear=True), patch.object(warm, "WAIT", None):
            while not (was := warm.latest_stamped(menu.CODE)):
                time.sleep(0.02)
            home.hold.touch()                   # before the next one makes a read of its own
            home.stamp.write_text(str(time.time()))
            self.assertEqual(server.wait(), 0)
            home.up()
            read, read_at = warm.latest_stamped(menu.CODE) or (None, 0)
        self.assertEqual(read, was[0])
        self.assertGreaterEqual(read_at, was[1])


if __name__ == "__main__":
    unittest.main()
