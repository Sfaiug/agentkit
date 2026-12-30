"""Only the warm server, or a tick's looker with none up, replaces the hook socket, even across an
install."""

from contextlib import chdir, ExitStack
import errno
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import unittest

from test_capacity_warm_archive import WarmProcesses

# A tick: it starts that command, and ends before it does
TICK = "import subprocess, sys; subprocess.Popen(sys.argv[1:]); sys.stdin.read()"


class HookSocket(WarmProcesses):
    def setUp(self):
        super().setUp()
        self.enterContext(chdir(self.home.state))

    def ask(self, count=1, resume=None):
        data = b"\0".join((b"acme", b"", b"Stop", b"", b"0"))
        with ExitStack() as stack:
            clients = []
            for _ in range(count):
                conn = stack.enter_context(socket.socket(socket.AF_UNIX))
                conn.settimeout(20)
                conn.connect(self.look.name)
                conn.sendall(len(data).to_bytes(4, "big") + data)
                clients.append(conn)
            if resume:
                os.kill(resume, signal.SIGCONT)
            for conn in clients:
                self.assertEqual(conn.recv(1), b"R")

    def test_retiring_looker_wakes_after_its_replacement_answers(self):
        self.look.touch()
        self.shared(PAUSE="before listen")
        self.stopped(self.looker)
        first = self.server.pid
        with socket.socket(socket.AF_UNIX) as probe:
            self.assertEqual(probe.connect_ex(self.look.name), errno.ECONNREFUSED)
        self.lose_server()
        self.start()
        self.heard("listening")
        self.ask()
        os.kill(self.looker, signal.SIGCONT)
        self.exited(self.looker)
        self.assertNotIn(self.looker, self.pids("fork"))
        self.ask(5)
        self.assertEqual(self.pids("unlink"), [first, self.server.pid])

    def test_a_ticks_looker_answers_until_the_server_of_a_menu_in_another_environment_does(self):
        tick = subprocess.Popen([sys.executable, "-c", TICK, sys.executable, self.script, "look"],
                                env=self.home.env, stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(self.stop, tick)
        alone = self.heard("listening")
        tick.communicate()
        self.ask()
        self.start("look")                      # the next tick's, beside it
        self.assertEqual(self.server.wait(timeout=20), 0)
        self.ask()
        self.home.stamp.write_text(str(time.time()))    # installed over, it goes on as the new code
        with ExitStack() as probes:
            self.until(lambda: b"warm.py" in Path(f"/proc/{alone}/cmdline").read_bytes()
                       and not probes.enter_context(socket.socket(socket.AF_UNIX)).connect_ex(
                           self.look.name), "the new code's looker")
        self.ask()
        self.home.env["XDG_CONFIG_HOME"] = str(self.home.root / ".config")   # a shell's, not cron's
        self.start()
        self.check_warm()
        self.exited(alone)
        self.until(lambda: len(self.pids("listening")) == 2, "the server's looker")
        self.ask()
        self.start("look")                      # ... and one beside the server
        self.assertEqual(self.server.wait(timeout=20), 0)
        self.assertEqual(len(self.pids("listening")), 2)

    def test_installed_looker_wakes_just_before_unlinking(self):
        legacy = self.home.socket.with_suffix(".look")
        legacy.touch()
        with subprocess.Popen([sys.executable, "-c", """
import os, socket, sys
name = sys.argv[1]
sys.stdin.read(1)
if os.path.lexists(name):
    os.unlink(name)
listener = socket.socket(socket.AF_UNIX)
listener.bind(name)
listener.listen(16)
""", legacy.name], stdin=subprocess.PIPE, env=self.home.env) as old:
            self.listening()
            self.ask()
            old.stdin.close()
            self.assertEqual(old.wait(timeout=20), 0)
        self.ask(5)

    def test_every_client_queued_at_first_listen_gets_ready(self):
        self.shared(PAUSE="listening")
        self.stopped(self.looker)
        self.ask(17, resume=self.looker)

    def test_no_parent_keeps_a_dead_lookers_listener_open(self):
        # A bar child inherits the listener until its first close. Stop before that fork.
        self.shared(PAUSE="listening")
        self.stopped(self.looker)
        self.check_warm()  # the server has also passed its close
        os.kill(self.looker, signal.SIGKILL)
        self.exited(self.looker)
        with socket.socket(socket.AF_UNIX) as probe:
            self.assertEqual(probe.connect_ex(self.look.name), errno.ECONNREFUSED)

    def test_failed_hook_bind_leaves_the_menu_warm_and_hooks_cold(self):
        self.look.mkdir()
        self.start()
        self.heard("reader first")
        self.check_warm()
        subprocess.run([sys.executable, self.home.warm.with_name("looker.py"), "acme", "",
                        "PermissionRequest", "Bash"], input=b"\0", env=self.home.env, check=True)
        self.assertEqual(json.loads((self.home.state / "hook-acme.json").read_text())["kind"], "Bash")


if __name__ == "__main__":
    unittest.main()
