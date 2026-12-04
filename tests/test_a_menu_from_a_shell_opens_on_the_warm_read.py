"""A menu opened from a shell (`ak`, `ak attach`) draws its first frame from the warm server's
last read (`agentkit/warm.py`, `latest`) and reads again behind it, under the same checkout and
environment rule as a forked popup (`warm._menu`) and only where its own code (`menu.CODE`) made
the read.  With another environment, other code, no socket, or a silent server, it reads first.
"""

import fcntl
import os
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest.mock import ANY, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, looker, menu, owner, update, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


class ShellWarmRead(Sandbox):
    def setUp(self):
        super().setUp()
        self.warm_state, self.warm_base = warm.place(str(config.REPO))
        Path(self.warm_state).mkdir(parents=True, exist_ok=True)
        self.sock_path = Path(self.warm_state) / f"{self.warm_base}.sock"
        self.lock_path = Path(self.warm_state) / f"{self.warm_base}.lock"

    def start_server(self, code=None):
        """A warm server in this HOME holding `READ` made under `code` (this menu's by default)."""
        made = menu.CODE if code is None else code
        lock = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pid = os.fork()
        if pid == 0:
            try:
                # as `warm._start` starts it: unmarked
                os.environ.pop(warm.MARK, None)
                os.environ.pop(warm.TMUX_OWNER, None)
                with patch.object(menu, "rows", lambda _cfg: (READ[0], [], READ[1])), \
                        patch.object(menu, "STIR", 0.01), \
                        patch.object(menu, "CODE", made), \
                        patch.object(warm, "WAIT", None), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(looker, "serve", lambda: os._exit(0)), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(lock)
            finally:
                os._exit(1)
        os.close(lock)

        def stop():
            self.sock_path.unlink(missing_ok=True)
            os.waitpid(pid, 0)

        self.addCleanup(stop)
        deadline = time.monotonic() + 30
        with patch.object(warm, "WAIT", None):
            while warm.latest(made) != READ:
                self.assertLess(time.monotonic(), deadline, "warm server never held a read")
                time.sleep(0.01)

    def watch_cold(self):
        """Build a menu as a shell does without starting its watcher thread; return (shown, read)."""
        live, shown = menu.Live(self.cfg), []
        self.addCleanup(live.close)
        live.watcher = object()                     # no thread: its read is this test's
        with patch.object(menu.Live, "read") as read_now:
            live.watch(shown)
        return shown, read_now

    def test_a_shell_menu_takes_the_warm_read_before_its_own_and_reads_behind_it(self):
        self.start_server()
        reads = []

        def read(_live, look=False, **_kw):
            reads.append((list(shown), look, threading.current_thread() is threading.main_thread()))

        with patch.dict(os.environ), patch.object(warm, "WAIT", None), \
                patch.object(menu, "STIR", 0.01), patch.object(menu.Live, "read", read):
            owner.mark("ak attach")                 # as `bin/ak` marks a shell menu before `menu.main`
            live, shown = menu.Live(self.cfg), []
            live.watch(shown)
            self.assertEqual(shown, READ)
            deadline = time.monotonic() + 30
            while not reads:
                self.assertLess(time.monotonic(), deadline, "never read again")
                time.sleep(0.01)
            live.close()
            live.watcher.join(30)
        self.assertEqual(reads[0], (READ, True, False))   # rows drawn first; read off main thread

    def test_another_compared_environment_name_reads_first(self):
        self.start_server()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "other-codex")}), \
                patch.object(warm, "WAIT", None):
            shown, read_now = self.watch_cold()
        self.assertEqual(shown, [])
        read_now.assert_called_once_with(look=True, began=ANY)

    def test_a_read_made_by_other_code_reads_first(self):
        self.start_server(code="other-code")
        with patch.object(warm, "WAIT", None):
            shown, read_now = self.watch_cold()
        self.assertEqual(shown, [])
        read_now.assert_called_once_with(look=True, began=ANY)

    def test_with_no_socket_the_menu_reads_first(self):
        self.assertFalse(self.sock_path.exists())
        shown, read_now = self.watch_cold()
        self.assertEqual(shown, [])
        read_now.assert_called_once_with(look=True, began=ANY)

    def test_a_silent_server_times_out_and_reads_first(self):
        accepted, release = threading.Event(), threading.Event()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        here = os.open(".", os.O_RDONLY)
        try:
            os.chdir(self.warm_state)
            listener.bind(self.sock_path.name)
            listener.listen(1)
        finally:
            os.fchdir(here)
            os.close(here)
        def silent():
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                accepted.set()
                release.wait(30)

        thread = threading.Thread(target=silent, daemon=True)
        thread.start()
        self.addCleanup(self.sock_path.unlink, missing_ok=True)
        self.addCleanup(thread.join, 30)
        self.addCleanup(listener.close)
        self.addCleanup(release.set)
        with patch.object(warm, "WAIT", 0.02):
            shown, read_now = self.watch_cold()
        self.assertTrue(accepted.wait(5), "menu never connected to the server socket")
        self.assertEqual(shown, [])
        read_now.assert_called_once_with(look=True, began=ANY)


if __name__ == "__main__":
    unittest.main()
