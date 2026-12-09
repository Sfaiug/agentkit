"""A foreground screen caps how long it waits on a silent warm server (`agentkit/warm.py`,
`_limit`): `latest`, `subscribe` and `stop_seat` take `wait`, and the shorter of it and WAIT
bounds the call, so a screen gives up within its own wait while a popup's start keeps WAIT.  A
limit not above zero, NaN included, never connects.  The server is a fake socket and the clock
stands at 0, so each timeout set on the socket is the limit itself, before and after connecting.
"""

import math
import os
from pathlib import Path
import pickle
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, menu, warm
from fixtures.sandbox import Sandbox

READ = [[{"name": "fix-api"}], []]
BODY = os.fsencode(menu.CODE) + b"\0" + pickle.dumps(READ)
# each call, what its server answers, and what the call gives answered and refused
CALLS = {
    "latest": (lambda wait: warm.latest(menu.CODE, wait=wait),
               len(BODY).to_bytes(4, "big") + BODY, lambda _conn: READ, None),
    "subscribe": (lambda wait: warm.subscribe(menu.CODE, wait=wait),
                  b"S", lambda conn: conn, None),
    "stop_seat": (lambda wait: warm.stop_seat("fix-api", wait=wait),
                  b"R", lambda _conn: True, False),
}


class FakeConn:
    """A server's socket answering `reply`, keeping every timeout set on it."""

    def __init__(self, reply):
        self.reply, self.timeouts, self.connected = reply, [], False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def connect(self, _address):
        self.connected = True

    def sendall(self, _data):
        pass

    def recv(self, size):
        chunk, self.reply = self.reply[:size], self.reply[size:]
        return chunk

    def setblocking(self, _flag):
        pass

    def close(self):
        pass


class BoundedWait(Sandbox):
    def setUp(self):
        super().setUp()
        os.environ.pop(warm.COLD, None)   # the Sandbox puts the environment back
        state, _ = warm.place(str(config.REPO))
        Path(state).mkdir(parents=True, exist_ok=True)   # `_at` opens it where its path is long
        self.stack.enter_context(patch.object(warm, "_same_uid", lambda _conn: True))
        self.stack.enter_context(patch.object(warm, "time", SimpleNamespace(monotonic=lambda: 0.0)))

    def call(self, name, most, wait):
        """`warm.<name>` with `wait` under WAIT `most`: what it gave, the fake server's socket,
        and whether a socket was made."""
        run, reply, _, _ = CALLS[name]
        conn = FakeConn(reply)
        with patch.object(warm, "WAIT", most), \
                patch.object(socket, "socket", return_value=conn) as made:
            return run(wait), conn, made.called

    def test_the_shorter_of_wait_and_WAIT_bounds_each_call(self):
        for name, (_, _, answered, _) in CALLS.items():
            for most, wait, limit in ((1.0, 0.05, 0.05), (1.0, None, 1.0), (0.05, 1.0, 0.05),
                                      (1.0, 10**400, 1.0), (None, 0.05, 0.05), (None, None, None)):
                with self.subTest(name=name, WAIT=most, wait=wait):
                    got, conn, _ = self.call(name, most, wait)
                    self.assertEqual(got, answered(conn))
                    self.assertTrue(conn.timeouts)
                    self.assertEqual(set(conn.timeouts), {limit})

    def test_a_limit_not_above_zero_never_connects(self):
        # a NaN on either side, whichever `min` would have kept; an int no float holds
        for most, wait in ((1.0, 0), (1.0, -1.0), (1.0, math.nan), (None, 0), (None, math.nan),
                           (0, 0.05), (0, None), (math.nan, 0.05), (math.nan, None),
                           (0, 10**400), (1.0, -(10**400))):
            for name, (_, _, _, refused) in CALLS.items():
                with self.subTest(name=name, WAIT=most, wait=wait):
                    got, _, made = self.call(name, most, wait)
                    self.assertEqual(got, refused)
                    self.assertFalse(made)
            conn = FakeConn(b"")
            with self.subTest(name="_ask", WAIT=most, wait=wait), \
                    patch.object(warm, "WAIT", most), self.assertRaises(TimeoutError):
                warm._ask(conn, b"read", wait=wait)
            self.assertFalse(conn.connected)
            self.assertEqual(conn.timeouts, [])


if __name__ == "__main__":
    unittest.main()
