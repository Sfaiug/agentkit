"""The warm server's last read with when it began (`agentkit/warm.py`, `latest_stamped`): the
server's reader stamps each read on the host's monotonic clock as it starts (`_read`), the server
keeps that stamp beside the read, dropping a frame with none it can trust (`serve`), and answers
`read_stamped` with it (`_menu`), so a menu keeps the newer of that read and its own.  Under
`latest`'s rule: another code, environment, a popup's fallback (`COLD`), a stamp no clock reads,
a truncated frame or a wait spent gives None.  `latest` and an unstamped reader stay as they were.
"""

import fcntl
import math
import os
from pathlib import Path
import pickle
import signal
import socket
import struct
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, live_sync, looker, menu, update, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], [("acme", [menu.Task(1, "moving", "acme-run")])]]


def framed(*bodies):
    return b"".join(len(body).to_bytes(4, "big") + body for body in bodies)


def stamped(at, read=READ, code=menu.CODE):
    """A `read_stamped` answer: `read` made by `code`, begun at `at`."""
    return framed(os.fsencode(code) + b"\0" + struct.pack("!d", at) + pickle.dumps(read))


class Peer:
    """A Unix socket's far end, in-process: it says `incoming` and keeps what it is sent."""

    def __init__(self, incoming=b""):
        self.incoming, self.sent, self.timeouts = incoming, [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def connect(self, _address):
        pass

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        chunk, self.incoming = self.incoming[:size], self.incoming[size:]
        return chunk


class Reader(unittest.TestCase):
    def frames(self, stamp):
        """`_read`'s frames, `stamp`ed or not, each read taking 0.3 of a clock its sleeps and CPU
        readings move too, until its server goes at 12; and when each read began."""
        clock = SimpleNamespace(now=1.0, began=[])

        def rows(_cfg, kept):
            clock.began.append(clock.now)
            clock.now += 0.3                       # the read takes its time: the stamp is before
            return READ[0], [], READ[1]

        def times():
            clock.now += 0.2                       # reading its CPU takes time too, before the read
            return (0.0,) * 5

        fake = SimpleNamespace(monotonic=lambda: clock.now,
                               sleep=lambda seconds: setattr(clock, "now", clock.now + seconds))
        tracker = SimpleNamespace(poll=lambda **_: None)
        reads, written = os.pipe()
        with patch.object(warm, "time", fake), patch.object(warm.os, "times", times), \
                patch.object(warm.os, "getppid", lambda: 4242 if clock.now < 12.0 else 1), \
                patch.object(warm.os, "nice"), patch.object(config, "load", return_value={}), \
                patch.object(live_sync, "ChangeTracker", lambda: tracker), \
                patch.object(menu, "rows", rows), patch.dict(menu._SWITCHES, clear=True), \
                patch.object(warm.os, "_exit", side_effect=SystemExit), \
                self.assertRaises(SystemExit):
            warm._read(written, 4242, stamped=stamp)
        os.close(written)
        with open(reads, "rb") as pipe:
            heard, frames = pipe.read(), []
        while heard:
            size = int.from_bytes(heard[:4], "big")
            frames.append(heard[4:4 + size])
            heard = heard[4 + size:]
        return frames, clock.began

    def test_each_read_is_stamped_with_the_clock_before_it_began_or_framed_alone(self):
        frames, began = self.frames(stamp=True)
        self.assertGreater(len(began), 1)
        self.assertEqual(frames, [struct.pack("!d", at) + pickle.dumps(READ) for at in began])
        frames, began = self.frames(stamp=False)
        self.assertEqual(frames, [pickle.dumps(READ)] * len(began))


class LiveServer(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop(warm.COLD, None)            # the Sandbox puts the environment back
        self.warm_state, self.warm_base = warm.place(str(config.REPO))
        Path(self.warm_state).mkdir(parents=True, exist_ok=True)

    def start_server(self, code=menu.CODE, reader=None):
        """A warm server in this HOME reading `READ` made under `code`, its reader `reader` where
        given, once `latest` gives what it holds."""
        base = Path(self.warm_state) / self.warm_base
        lock = os.open(f"{base}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pid = os.fork()
        if pid == 0:
            try:
                os.environ.pop(warm.MARK, None)    # as `warm._start` starts it: unmarked
                os.environ.pop(warm.TMUX_OWNER, None)
                with patch.object(menu, "rows", lambda _cfg, **_kw: (READ[0], [], READ[1])), \
                        patch.object(warm, "_read", reader or warm._read), \
                        patch.object(menu, "STIR", 0.01), patch.object(menu, "CODE", code), \
                        patch.object(warm, "WAIT", None), \
                        patch.object(warm, "_resident", lambda: None), \
                        patch.object(looker, "serve", lambda *_a, **_kw: os._exit(0)), \
                        patch.object(update, "outdated", lambda: False):
                    warm.serve(lock)
            finally:
                os._exit(1)
        os.close(lock)
        self.addCleanup(os.waitpid, pid, 0)
        self.addCleanup(Path(f"{base}.sock").unlink, missing_ok=True)   # the server leaves
        deadline = time.monotonic() + 30
        while warm.latest(code, wait=deadline - time.monotonic()) is None:
            self.assertGreater(deadline - time.monotonic(), 0, "warm server never held a read")
            time.sleep(0.01)

    def test_the_last_read_comes_with_when_it_began(self):
        before = time.monotonic()
        self.start_server()
        read, read_at = warm.latest_stamped(menu.CODE)
        self.assertEqual(read, READ)
        self.assertTrue(before <= read_at <= time.monotonic())   # the host's clock, in the reader
        self.assertEqual(warm.latest(menu.CODE), READ)

    def test_another_code_or_environment_or_a_popup_s_fallback_gets_none(self):
        self.start_server(code="other-code")
        self.assertIsNone(warm.latest_stamped(menu.CODE))
        self.assertEqual(warm.latest_stamped("other-code")[0], READ)
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "other-codex")}):
            self.assertIsNone(warm.latest_stamped("other-code"))
        with patch.dict(os.environ, {warm.COLD: "1"}):
            self.assertIsNone(warm.latest_stamped("other-code"))
            self.assertEqual(os.environ.get(warm.COLD), "1")   # left for `latest` to take

    def test_a_frame_with_no_stamp_to_trust_never_replaces_the_last_read(self):
        def head(at, began_on=pickle.dumps(None), size=None):   # when it began, on what
            return struct.pack("!dI", at, len(began_on) if size is None else size) + began_on

        def reader(out, server=None, stamped=False, with_stamp=False, **_kw):
            self.assertTrue(stamped and with_stamp)
            other = pickle.dumps(["other"])
            os.write(out, framed(head(7.0) + pickle.dumps(READ), b"short", head(8.0),
                                 *(head(at) + other for at in (math.nan, math.inf, -math.inf)),
                                 *(head(8.0, b"\xff" * 3, size) + other
                                   for size in (0, 3, 1 << 20))))
            while os.getppid() == server:
                time.sleep(0.01)
            os._exit(0)

        self.start_server(reader=reader)
        self.assertEqual(warm.latest_stamped(menu.CODE), (READ, 7.0))


class Answers(Sandbox):
    """`latest_stamped` and the server's fork (`_menu`) against an in-process peer."""

    def setUp(self):
        super().setUp()
        os.environ.pop(warm.COLD, None)
        Path(warm.place(str(config.REPO))[0]).mkdir(parents=True, exist_ok=True)
        self.stack.enter_context(patch.object(warm, "_same_uid", lambda _conn: True))
        self.stack.enter_context(patch.object(warm, "time", SimpleNamespace(monotonic=lambda: 0.0)))

    def ask(self, answer, wait=None):
        """`latest_stamped` of a server answering `answer`: what it gave and the server's end."""
        peer = Peer(answer)
        with patch.object(socket, "socket", return_value=peer):
            return warm.latest_stamped(menu.CODE, wait=wait), peer

    def test_a_stamp_no_clock_reads_a_truncated_frame_or_other_code_gets_none(self):
        self.assertEqual(self.ask(stamped(5.0))[0], (READ, 5.0))
        body = os.fsencode(menu.CODE) + b"\0"
        for answer in (stamped(math.nan), stamped(math.inf), stamped(-math.inf),
                       stamped(5.0, code="other-code"), stamped(5.0, read=["no", "read", "here"]),
                       framed(body + struct.pack("!d", 5.0)[:7]),     # a stamp cut short
                       framed(body + struct.pack("!d", 5.0)),         # a stamp and no read
                       stamped(5.0)[:-1]):
            with self.subTest(answer=answer):
                self.assertIsNone(self.ask(answer)[0])

    def test_wait_bounds_the_call_and_a_spent_one_never_connects(self):
        with patch.object(warm, "WAIT", 1.0):
            got, peer = self.ask(stamped(5.0), wait=0.05)
            self.assertEqual((got, set(peer.timeouts)), ((READ, 5.0), {0.05}))
            for wait in (0, -1.0, math.nan):
                got, peer = self.ask(stamped(5.0), wait=wait)
                self.assertEqual((got, peer.timeouts), (None, []), wait)

    def test_the_server_s_fork_answers_with_a_stamp_only_one_it_can_trust(self):
        home = os.environ["HOME"]

        def answer(word, read_at):
            peer = Peer(framed(b"\0".join([os.fsencode(str(config.REPO)), word,
                                            b"HOME=" + os.fsencode(home)])))
            with patch.object(socket, "recv_fds",
                              lambda conn, size, _n: (conn.recv(size), [], 0, None)), \
                    patch.object(signal, "signal"), \
                    patch.object(warm.os, "_exit", side_effect=SystemExit), \
                    self.assertRaises(SystemExit):
                warm._menu(peer, pickle.dumps(READ), ["HOME"], [home], read_at=read_at)
            return b"".join(peer.sent)

        self.assertEqual(answer(b"read_stamped", 5.0), stamped(5.0))
        for read_at in (None, math.nan, math.inf):
            self.assertEqual(answer(b"read_stamped", read_at), b"", read_at)
            self.assertEqual(answer(b"read", read_at),
                             framed(os.fsencode(menu.CODE) + b"\0" + pickle.dumps(READ)))


if __name__ == "__main__":
    unittest.main()
