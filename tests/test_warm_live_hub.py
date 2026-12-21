"""A seat stopped through the warm server (`agentkit/warm.py`, `stop_seat`): a fork of the server,
its imports done, stops the seat as `menu.teardown`'s process does -- under the caller's owner
environment, unmarked and naming no seat, marked `seat stop`, in a session of its own -- and only
once the caller says go to its ready.  A dry run, a name the server cannot take, a manifest
unread, another environment or user, a caller given up on, and no server or a silent one stop
nothing there, for the caller to stop the seat cold.  Each server here records the stops its forks
make rather than make them, and reads again every POLL, waking a screen subscribed to it.
"""

import fcntl
import json
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, looker, menu, orch, owner, update, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


class StopSeat(Sandbox):
    def setUp(self):
        super().setUp()
        # each wait on a server bounded: a silent one fails a test rather than hang it
        self.stack.enter_context(patch.object(warm, "WAIT", 30))
        self.state, base = warm.place(str(config.REPO))
        Path(self.state).mkdir(parents=True, exist_ok=True)
        self.sock = Path(self.state) / f"{base}.sock"
        self.log = self.root / "stops"

    def serve(self):
        """A warm server in this HOME whose forks record each stop to `log`."""
        log = self.log

        def close_seat(name, dry_run, refused=None):
            with open(log, "a") as file:
                file.write(json.dumps({"name": name, "dry_run": dry_run,
                                       "refused": refused is orch.leave_notice,
                                       "leads": os.getsid(0) == os.getpid(),
                                       "cwd": os.getcwd(),
                                       "env": dict(os.environ)}) + "\n")

        lock = os.open(Path(self.state) / f"{self.sock.stem}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pid = os.fork()
        if pid == 0:
            try:
                # as `warm._start` starts it: unmarked
                os.environ.pop(warm.MARK, None)
                os.environ.pop(warm.TMUX_OWNER, None)
                with patch.object(menu, "rows", lambda _cfg, **_kw: (READ[0], [], READ[1])), \
                        patch.object(menu, "close_seat", close_seat), \
                        patch.object(menu, "STIR", 0.01), \
                        patch.object(warm, "LIST_EVERY", 0), \
                        patch.object(warm, "WAIT", None), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(looker, "serve", lambda *_a, **_kw: os._exit(0)), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(lock)
            finally:
                os._exit(1)
        os.close(lock)

        def stop():
            self.sock.unlink(missing_ok=True)
            os.waitpid(pid, 0)

        self.addCleanup(stop)
        deadline = time.monotonic() + 30
        while warm.latest(menu.CODE) != READ:
            self.assertLess(time.monotonic(), deadline, "warm server never held a read")
            time.sleep(0.01)

    def stops(self, count):
        """The stops the server's forks made, once `count` are."""
        deadline = time.monotonic() + 30
        while True:
            text = self.log.read_text() if self.log.exists() else ""
            lines = [line for line in text.splitlines(True) if line.endswith("\n")]   # written
            if len(lines) >= count:
                return [json.loads(line) for line in lines]
            self.assertLess(time.monotonic(), deadline, "no stop made")
            time.sleep(0.01)

    def test_a_stop_runs_as_a_cold_one_would_in_a_fork_of_the_server(self):
        self.serve()
        # in the popup over seat `popup-seat`, under `ak attach`'s mark
        with patch.dict(os.environ, {config.SESSION_ENV: "popup-seat",
                                     warm.MARK: "1 2 3 4 ak attach"}):
            environ = owner.unmarked(config.owner_env())
            self.assertTrue(warm.stop_seat("fix-api"))
        [stop] = self.stops(1)
        mark = stop["env"].pop(warm.MARK)
        self.assertTrue(mark.endswith(" seat stop"), mark)
        self.assertNotIn(config.SESSION_ENV, environ)
        self.assertEqual(stop, {"name": "fix-api", "dry_run": False, "refused": True,
                                "leads": True, "cwd": str(config.REPO), "env": environ})

    def test_what_is_refused_or_never_told_to_go_stops_nothing(self):
        self.serve()
        for name, dry_run in (("acme-run", True), ("", False), ("acme\0run", False),
                              ("\ud800", False), (None, False), (b"acme-run", False)):
            with self.subTest(name=name, dry_run=dry_run):
                self.assertFalse(warm.stop_seat(name, dry_run))
        for number, manifest in enumerate(("not = toml =\n", "[launch]\nseat_env = 1\n")):
            adapters = self.root / f"adapters-{number}"
            adapters.mkdir()
            (adapters / "acme.toml").write_text(manifest)
            with self.subTest(manifest=manifest), \
                    patch.dict(os.environ, {config.ADAPTER_DIR_ENV: str(adapters)}), \
                    patch.object(socket, "socket") as connected:
                self.assertFalse(warm.stop_seat("acme-run"))
                connected.assert_not_called()
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "other-codex")}):
            self.assertFalse(warm.stop_seat("acme-run"))
        with patch.object(warm.os, "geteuid", return_value=os.geteuid() + 1):
            self.assertFalse(warm.stop_seat("acme-run"))
        # a caller paused past WAIT once it asked: its fork's ready unheard, and no go
        clock, ask = SimpleNamespace(now=0.0), warm._ask

        def paused(*args, **kwargs):
            deadline = ask(*args, **kwargs)
            clock.now += warm.WAIT
            return deadline

        with patch.object(warm, "time", SimpleNamespace(monotonic=lambda: clock.now)), \
                patch.object(warm, "_ask", paused):
            self.assertFalse(warm.stop_seat("acme-run"))
        # the server's own refusals: a dry run, no name, no dry-run word
        for words in ((b"acme-run", b"1"), (b"", b"0"), (b"acme-run",)):
            with self.subTest(words=words), socket.socket(socket.AF_UNIX) as conn:
                warm._ask(conn, b"stop", *words, environ=owner.unmarked(config.owner_env()))
                self.assertEqual(conn.recv(1), b"")
        # its ready said, but the caller goes rather than say go
        with socket.socket(socket.AF_UNIX) as conn:
            warm._ask(conn, b"stop", b"acme-run", b"0", environ=owner.unmarked(config.owner_env()))
            self.assertEqual(conn.recv(1), b"R")
        self.assertTrue(warm.stop_seat("fix-api"))
        self.assertEqual([stop["name"] for stop in self.stops(1)], ["fix-api"])

    def test_the_server_strips_any_seat_a_caller_sends(self):
        self.serve()
        with patch.dict(os.environ, {config.SESSION_ENV: "popup-seat",
                                     warm.TMUX_OWNER: "popup-seat", warm.COLD: "1"}), \
                socket.socket(socket.AF_UNIX) as conn:
            warm._ask(conn, b"stop", b"fix-api", b"0")     # this environment, whole
            self.assertEqual(conn.recv(1), b"R")
            conn.sendall(b"G")
        [stop] = self.stops(1)
        for name in (config.SESSION_ENV, warm.TMUX_OWNER, warm.COLD):
            self.assertNotIn(name, stop["env"])

    def test_a_foreign_peer_is_never_ready(self):
        data = b"\0".join([os.fsencode(config.REPO), b"stop", b"fix-api", b"0"])
        for uid, ready in ((os.geteuid() + 1, b""), (os.geteuid(), b"R")):
            ours, theirs = socket.socketpair()
            self.addCleanup(ours.close)
            ours.sendall(len(data).to_bytes(4, "big") + data)
            ours.shutdown(socket.SHUT_WR)     # and gone rather than say go
            with patch.object(warm.os, "geteuid", return_value=uid), \
                    patch.object(warm.os, "_exit", side_effect=sys.exit), \
                    self.assertRaises(SystemExit):
                warm._menu(theirs, None, [], [])
            theirs.close()
            self.assertEqual(ours.recv(1), ready)

    def test_go_said_is_true_whatever_the_close(self):
        class Failing(socket.socket):
            def close(self):
                super().close()
                raise OSError("closing")

        ours, fork = socket.socketpair()
        self.addCleanup(fork.close)
        fork.sendall(b"R")
        conn = Failing(socket.AF_UNIX, socket.SOCK_STREAM, fileno=ours.detach())
        with patch.object(socket, "socket", return_value=conn), \
                patch.object(warm, "_ask", return_value=None):
            self.assertTrue(warm.stop_seat("fix-api"))
        fork.settimeout(30)
        self.assertEqual(fork.recv(1), b"G")

    def test_no_server_or_a_silent_one_stops_nothing(self):
        self.assertFalse(warm.stop_seat("fix-api"))
        with socket.socket(socket.AF_UNIX) as silent, patch.object(warm, "WAIT", 0.05):
            warm._at(silent.bind, self.state, self.sock.name)
            silent.listen()
            self.assertFalse(warm.stop_seat("fix-api"))

    def test_a_screen_subscribed_and_a_stop_share_one_server(self):
        self.serve()
        screen = warm.subscribe(menu.CODE)
        self.assertIsNotNone(screen)
        self.addCleanup(screen.close)
        self.assertTrue(warm.stop_seat("fix-api"))
        self.assertEqual([stop["name"] for stop in self.stops(1)], ["fix-api"])
        screen.settimeout(30)
        self.assertEqual(screen.recv(1), b".")    # still woken at each read


if __name__ == "__main__":
    unittest.main()
