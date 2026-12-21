"""An open screen wakes at each read the warm server's reader makes (`agentkit/warm.py`,
`subscribe`): the server sends each subscriber b"." per frame, for it to ask `latest`.  Only this
user, this checkout's compared environment and its own code (`menu.CODE`) subscribe; a subscriber
gone is let go; past MAX_SUBSCRIBERS the oldest goes, and only for one that heard its b"S".  Each
server here reads again every POLL and shares with the test the channel its menus' forks hand it
subscribers on (`_menu`), so the test hands it what no client could on cue: an end already
closed, one that cannot take a byte more, or no socket at all: a pipe or a file, never written.
"""

import errno
import fcntl
import os
from pathlib import Path
import select
import selectors
import socket
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, looker, menu, update, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


class Subscribe(Sandbox):
    def setUp(self):
        super().setUp()
        # each wait on a server bounded: a silent one fails a test rather than hang it
        self.stack.enter_context(patch.object(warm, "WAIT", 30))

    def serve(self, most=warm.MAX_SUBSCRIBERS):
        """A warm server in this HOME waking at most `most` subscribers: the sending end of the
        channel it takes them on."""
        state, base = warm.place(str(config.REPO))
        Path(state).mkdir(parents=True, exist_ok=True)
        sock = Path(state) / f"{base}.sock"
        rx, tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        lock = os.open(Path(state) / f"{base}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pid = os.fork()
        if pid == 0:
            try:
                # as `warm._start` starts it: unmarked
                os.environ.pop(warm.MARK, None)
                os.environ.pop(warm.TMUX_OWNER, None)
                with patch.object(menu, "rows", lambda _cfg, **_kw: (READ[0], [], READ[1])), \
                        patch.object(menu, "STIR", 0.01), \
                        patch.object(warm, "LIST_EVERY", 0), \
                        patch.object(warm, "MAX_SUBSCRIBERS", most), \
                        patch.object(warm, "WAIT", None), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(socket, "socketpair", return_value=(rx, tx)), \
                        patch.object(looker, "serve", lambda *_a, **_kw: os._exit(0)), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(lock)
            finally:
                os._exit(1)
        os.close(lock)
        rx.close()
        self.addCleanup(tx.close)

        def stop():
            sock.unlink(missing_ok=True)
            os.waitpid(pid, 0)

        self.addCleanup(stop)
        deadline = time.monotonic() + 30
        while warm.latest(menu.CODE) != READ:
            self.assertLess(time.monotonic(), deadline, "warm server never held a read")
            time.sleep(0.01)
        return tx

    def admit(self, tx):
        """A subscriber handed the server as `_menu` hands one: the test's end, once it heard
        b"S"."""
        ours, theirs = socket.socketpair()
        socket.send_fds(tx, [b"S"], [theirs.fileno()])
        theirs.close()
        self.addCleanup(ours.close)
        ours.settimeout(30)
        self.assertEqual(ours.recv(1), b"S")
        return ours

    def gone(self, ours):
        """Whether the server let `ours` go: its wakes read, then EOF."""
        ours.setblocking(False)
        try:
            while ours.recv(1 << 16):
                pass
        except BlockingIOError:
            return False
        return True

    def test_a_subscriber_wakes_at_each_new_read(self):
        self.serve()
        conn = warm.subscribe(menu.CODE)
        self.assertIsNotNone(conn)
        self.addCleanup(conn.close)
        self.assertFalse(conn.getblocking())
        conn.settimeout(30)
        self.assertEqual(conn.recv(1), b".")
        self.assertEqual(conn.recv(1), b".")

    def test_other_code_or_compared_environment_subscribes_nothing(self):
        self.serve()
        for code in ("other-code", menu.CODE + "\0x", "\ud800", os.fsencode(menu.CODE)):
            with self.subTest(code=code):
                self.assertIsNone(warm.subscribe(code))
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "other-codex")}):
            self.assertIsNone(warm.subscribe(menu.CODE))
        conn = warm.subscribe(menu.CODE)     # the same server takes its own
        self.assertIsNotNone(conn)
        conn.close()

    def test_a_foreign_peer_is_refused_by_both_ends(self):
        self.serve()
        with patch.object(warm.os, "geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(warm.subscribe(menu.CODE))
        # a menu's fork as the server runs it, for a foreign peer, then for this user's
        rx, tx = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(rx.close)
        self.addCleanup(tx.close)
        data = b"\0".join([os.fsencode(config.REPO), b"subscribe", os.fsencode(menu.CODE)])
        for uid in (os.geteuid() + 1, os.geteuid()):
            ours, theirs = socket.socketpair()
            self.addCleanup(ours.close)
            self.addCleanup(theirs.close)
            ours.sendall(len(data).to_bytes(4, "big") + data)
            with patch.object(warm.os, "geteuid", return_value=uid), \
                    patch.object(warm.os, "_exit", side_effect=sys.exit), \
                    self.assertRaises(SystemExit):
                warm._menu(theirs, None, [], [], tx)
        handed, fds, _, _ = socket.recv_fds(rx, 1, 1)   # this user's alone
        for fd in fds:
            os.close(fd)
        self.assertEqual((handed, len(fds)), (b"S", 1))
        rx.setblocking(False)
        self.assertRaises(BlockingIOError, rx.recv, 1)

    def test_with_no_descriptor_left_nothing_subscribes(self):
        emfile = OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        with patch.object(socket, "socket", side_effect=emfile):
            self.assertIsNone(warm.subscribe(menu.CODE))

    def test_a_slow_server_holds_a_screen_no_longer_than_wait(self):
        clock, timeouts = SimpleNamespace(now=0.0), []

        class Slow:             # most of WAIT to connect, then never reads the request
            def settimeout(self, seconds):
                timeouts.append(seconds)

            def connect(self, _address):
                clock.now += 0.75

            def sendall(self, _data):
                raise TimeoutError("timed out")

            def close(self):
                pass

        with patch.object(warm, "WAIT", 1.0), \
                patch.object(warm, "time", SimpleNamespace(monotonic=lambda: clock.now)), \
                patch.object(warm, "_at", lambda act, *_: act(None)), \
                patch.object(warm, "_same_uid", return_value=True), \
                patch.object(socket, "socket", return_value=Slow()):
            self.assertIsNone(warm.subscribe(menu.CODE))
        self.assertEqual(timeouts, [1.0, 0.25])     # the request sent in what WAIT left

    def test_a_subscriber_gone_is_let_go_and_evicts_nobody(self):
        tx = self.serve(most=2)
        first, second = self.admit(tx), self.admit(tx)
        second.close()
        third = self.admit(tx)
        self.assertEqual(third.recv(1), b".")   # a read past third's admission, and any eviction
        self.assertFalse(self.gone(first))

    def test_one_the_server_cannot_watch_evicts_nobody(self):
        class Full(selectors.DefaultSelector):      # no room past the first subscriber
            def register(self, fileobj, events, data=None):
                if len(self.get_map()) > 3:         # the listener, the reader's pipe, the channel
                    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
                return super().register(fileobj, events, data)

        with patch.object(selectors, "DefaultSelector", Full):
            tx = self.serve(most=1)
        first, second = self.admit(tx), self.admit(tx)
        self.assertEqual(second.recv(1), b"")       # let go
        self.assertFalse(self.gone(first))
        first.settimeout(30)
        self.assertEqual(first.recv(1), b".")       # and the server still wakes the rest

    def test_past_the_most_the_oldest_goes_only_for_one_that_heard_its_s(self):
        tx = self.serve(most=2)
        first, second = self.admit(tx), self.admit(tx)
        closed, peer = socket.socketpair()
        peer.close()
        full, filled = socket.socketpair()
        full.setblocking(False)
        for size in (1 << 16, 1):
            try:
                while True:
                    full.send(b"x" * size)
            except BlockingIOError:
                pass
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        os.set_blocking(reader, False)
        file = tempfile.TemporaryFile(buffering=0)
        self.addCleanup(file.close)
        file.write(b"fix-api")
        file.seek(0)
        for candidate in (closed.detach(), writer, os.dup(file.fileno()), full.detach()):
            socket.send_fds(tx, [b"S"], [candidate])
            os.close(candidate)
        hung_up = select.poll()     # read nothing: a byte read would let the full one hear
        hung_up.register(filled, select.POLLHUP)
        self.assertTrue(hung_up.poll(30_000))   # it let the full one go, and those before
        filled.close()
        self.assertEqual(os.read(reader, 1), b"")       # the pipe let go, never written
        self.assertEqual(os.pread(file.fileno(), 64, 0), b"fix-api")
        self.assertFalse(self.gone(first))
        self.assertFalse(self.gone(second))
        third = self.admit(tx)
        self.assertEqual(third.recv(1), b".")   # a read past third's admission, and its eviction
        self.assertTrue(self.gone(first))
        self.assertFalse(self.gone(second))


if __name__ == "__main__":
    unittest.main()
