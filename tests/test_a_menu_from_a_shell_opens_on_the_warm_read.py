"""A menu opened from a shell (`ak`, `ak attach`) draws its first frame from the warm server's
last read (`agentkit/warm.py`, `latest`) and reads again behind it, under the same checkout and
environment rule as a forked popup (`warm._menu`) and only where this user and its own code
(`menu.CODE`) made the read.  With another environment, other code, no socket, a silent server,
a foreign peer, or after a popup's own fallback, it reads first; where none answered it and an
install is stamped, it starts a server for the next.
"""

import _socket
from contextlib import ExitStack
import ctypes
import fcntl
import os
from pathlib import Path
import pickle
import signal
import socket
import struct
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


class FakeClock:
    """`time` as `warm.latest` sees it, moved only by the test's fake socket."""

    def __init__(self, now=100.0):
        self.now = now

    def monotonic(self):
        return self.now


class PeerDouble:
    """An in-process Unix socket peer: no wall-clock wait, controllable UID and reply."""

    def __init__(self, uid, *, recv=None):
        self.uid, self._recv = uid, recv
        self.timeouts, self.sent = [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def connect(self, _address):
        pass

    def getsockopt(self, level, option, size):
        if hasattr(socket, "SO_PEERCRED") and (level, option) == (socket.SOL_SOCKET, socket.SO_PEERCRED):
            return struct.pack("iII", 1, self.uid, os.getegid())[:size]
        if (level, option) == (getattr(socket, "SOL_LOCAL", 0), getattr(socket, "LOCAL_PEERCRED", 1)):
            return struct.pack("IIh2x16I", 0, self.uid, 1, os.getegid(), *([0] * 15))[:size]
        raise AssertionError(f"unexpected getsockopt({level}, {option}, {size})")

    def sendmsg(self, buffers, _ancillary):
        self.sent.append(buffers[0])
        return len(buffers[0])

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        return self._recv(size)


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
                with patch.object(menu, "rows", lambda _cfg, **_kw: (READ[0], [], READ[1])), \
                        patch.object(menu, "STIR", 0.01), \
                        patch.object(menu, "CODE", made), \
                        patch.object(warm, "WAIT", None), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(looker, "serve", lambda *_a, **_kw: os._exit(0)), \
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
        while True:
            left = deadline - time.monotonic()
            self.assertGreater(left, 0, "warm server never held a read")
            with patch.object(warm, "WAIT", left):    # a silent server times out by the deadline
                if warm.latest(made) == READ:
                    return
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

    def test_with_none_up_only_the_installed_checkout_starts_a_server(self):
        live = Path.home() / "agentkit"
        for starts, before in ((False, lambda: None),        # no install is stamped
                               (True, lambda: (config.STATE / "installed-at").write_text("1\n")),
                               (False, live.mkdir)):         # another checkout is the installed one
            before()
            with patch.object(warm.os, "posix_spawn") as started:
                self.watch_cold()
            self.assertEqual([call.args[1][1:] for call in started.mock_calls],
                             [[str(REPO / "agentkit" / "warm.py"), "serve"]] * starts)

    def test_a_silent_or_trickling_server_never_waits_past_wait_and_reads_first(self):
        clock = FakeClock()

        def trickle(_size):
            clock.now += 0.6 * warm.WAIT
            return b"\x00"                          # one byte at a time: past WAIT on the 2nd

        peer = PeerDouble(os.geteuid(), recv=trickle)
        with patch.object(warm, "time", clock), patch.object(socket, "socket", return_value=peer):
            shown, read_now = self.watch_cold()
        self.assertEqual(shown, [])
        read_now.assert_called_once_with(look=True, began=ANY)
        self.assertTrue(peer.timeouts)
        self.assertTrue(all(0 < t <= warm.WAIT for t in peer.timeouts), peer.timeouts)
        self.assertLess(peer.timeouts[-1], warm.WAIT)

    def test_a_foreign_uid_peer_gets_no_environment_and_no_unpickle(self):
        frame = os.fsencode(menu.CODE) + b"\0" + pickle.dumps(READ)
        incoming = len(frame).to_bytes(4, "big") + frame

        def serve(size):
            nonlocal incoming
            chunk, incoming = incoming[:size], incoming[size:]
            return chunk

        peer = PeerDouble(os.geteuid() + 1, recv=serve)
        with patch.dict(os.environ, {"ACME_TOKEN": "synthetic-token"}), \
                patch.object(socket, "socket", return_value=peer), \
                patch.object(warm, "handed", return_value=None), \
                patch.object(pickle, "loads") as decode:
            shown, read_now = self.watch_cold()
        self.assertEqual(shown, [])
        self.assertEqual(peer.sent, [])
        decode.assert_not_called()
        read_now.assert_called_once_with(look=True, began=ANY)

    def test_a_popup_fallen_back_from_a_silent_server_never_waits_a_second_time(self):
        waits = []

        def silent(_size):
            waits.append(peer.timeouts[-1])
            raise TimeoutError("silent")

        peer = PeerDouble(os.geteuid(), recv=silent)

        def exec_menu(_python, _argv):
            shown, read_now = self.watch_cold()
            self.assertEqual(shown, [])
            read_now.assert_called_once_with(look=True, began=ANY)
            raise SystemExit(0)

        with patch.dict(os.environ), patch.object(_socket, "socket", return_value=peer), \
                patch.object(socket, "socket", return_value=peer), \
                patch.object(warm.os, "execv", side_effect=exec_menu):
            with self.assertRaises(SystemExit) as ended:
                warm.client(str(config.REPO), ["attach", "--overlay"])
        self.assertEqual(ended.exception.code, 0)
        self.assertEqual(len(waits), 1)
        self.assertNotIn(warm.COLD, os.environ)

    def test_darwin_peer_uid_check_accepts_same_user_and_refuses_foreign_user(self):
        # Darwin CPython exposes LOCAL_PEERCRED or native getpeereid, never SO_PEERCRED.
        for with_local_peercred in (True, False):
            for uid, expected in ((os.geteuid(), True), (os.geteuid() + 1, False)):
                with self.subTest(local_peercred=with_local_peercred, same_uid=expected), \
                        ExitStack() as stack:
                    peer = PeerDouble(uid)
                    peer.fileno = lambda: 3

                    def fake_getpeereid(_fd, out_uid, out_gid):
                        ctypes.cast(out_uid, ctypes.POINTER(ctypes.c_uint))[0] = uid
                        ctypes.cast(out_gid, ctypes.POINTER(ctypes.c_uint))[0] = os.getegid()
                        return 0

                    saved = {k: getattr(socket, k) for k in ("SO_PEERCRED", "LOCAL_PEERCRED")
                             if hasattr(socket, k)}
                    stack.enter_context(patch.dict(vars(socket), saved))
                    if hasattr(socket, "SO_PEERCRED"):
                        del socket.SO_PEERCRED
                    if with_local_peercred:
                        socket.LOCAL_PEERCRED = 1
                    elif hasattr(socket, "LOCAL_PEERCRED"):
                        del socket.LOCAL_PEERCRED
                    stack.enter_context(patch.object(sys, "platform", "darwin"))
                    stack.enter_context(patch.object(
                        ctypes.CDLL, "getpeereid", side_effect=fake_getpeereid, create=True))
                    self.assertIs(warm._same_uid(peer), expected)

    def test_darwin_foreign_uid_is_refused_by_both_ends_even_in_a_private_state(self):
        self.warm_state_path = Path(self.warm_state)
        self.warm_state_path.chmod(0o700)
        request = os.fsencode(config.REPO) + b"\0read\0HOME=" + os.fsencode(str(self.root))
        incoming = request

        def recv(size):
            nonlocal incoming
            chunk, incoming = incoming[:size], incoming[size:]
            return chunk

        from_shell = PeerDouble(os.geteuid() + 1, recv=recv)
        from_server = PeerDouble(os.geteuid() + 1)
        here = os.open(".", os.O_RDONLY)
        self.addCleanup(os.close, here)
        self.addCleanup(os.fchdir, here)
        os.chdir(self.warm_state)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(self.sock_path.name)
            listener.listen()
            saved = {k: getattr(socket, k) for k in ("SO_PEERCRED", "LOCAL_PEERCRED")
                     if hasattr(socket, k)}
            with patch.dict(vars(socket), {**saved, "LOCAL_PEERCRED": 1}), \
                    patch.object(socket, "socket", return_value=from_server), \
                    patch.object(socket, "recv_fds",
                                 return_value=(len(request).to_bytes(4, "big"), [], 0, None)), \
                    patch.object(signal, "signal"), \
                    patch.object(warm.os, "_exit", side_effect=sys.exit):
                if hasattr(socket, "SO_PEERCRED"):
                    del socket.SO_PEERCRED
                self.assertIsNone(warm.latest(menu.CODE))
                with self.assertRaises(SystemExit) as ended:
                    warm._menu(from_shell, pickle.dumps(READ), ["HOME"], [str(self.root)])
                self.assertEqual(ended.exception.code, 0)
        self.assertEqual(from_server.sent, [])
        self.assertEqual(from_shell.sent, [])

    def test_a_searchable_only_cwd_under_a_long_home_still_gets_the_warm_read(self):
        long_home = self.root / ("long-" * 24)
        cwd = self.root / "cwd"
        cwd.mkdir(mode=0o300)
        self.addCleanup(cwd.chmod, 0o700)
        here = os.open(".", os.O_RDONLY)
        self.addCleanup(os.close, here)
        self.addCleanup(os.fchdir, here)
        with patch.dict(os.environ, {"HOME": str(long_home)}):
            self.warm_state, self.warm_base = warm.place(str(config.REPO))
            Path(self.warm_state).mkdir(parents=True, exist_ok=True)
            self.sock_path = Path(self.warm_state) / f"{self.warm_base}.sock"
            self.lock_path = Path(self.warm_state) / f"{self.warm_base}.lock"
            self.assertGreater(len(os.fsencode(self.sock_path)), 108)
            self.start_server()
            os.chdir(cwd)
            with patch.object(warm, "WAIT", None):
                self.assertEqual(warm.latest(menu.CODE), READ)
            self.assertEqual(Path.cwd(), cwd)


if __name__ == "__main__":
    unittest.main()
