"""A seat renamed while `ak run status` reads who holds a core
(tests/test_key_a_seat_holding_a_core_shows_in_status.py) is named once, with the longest of its
scopes, not under both names.

Black-box: `watch.json` names two scopes of one launch name and its state file is a regular file
holding a rename pointer (a named pipe is refused without waiting by `config.read_regular`),
watched with inotify for opens and closes.  Resolving to the renamed name in a single open leaves
no second read where a rename between the scopes could show both names.  No wait is real.  Scopes
of two launch names are not covered: the owner accepted that one (`cores.holding`).
"""

import ctypes
import os
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home

# A close between each two opens, or the kernel coalesces consecutive opens into one.
IN_OPEN, IN_CLOSE, IN_Q_OVERFLOW = 0x20, 0x18, 0x4000
EVENT = struct.Struct("iIII")


class ACoreHolderRenamedMeanwhile(unittest.TestCase):
    def test_two_scopes_of_one_seat_renamed_between_them_are_one_row(self):
        with Home() as home:
            home.write(".agentkit/state/watch.json", {"seat_cores": {
                "agentkit-seat-fix-api-89abcdef.scope": {"at": 720, "since": 180},
                "agentkit-seat-fix-api-0123abcd.scope": {"at": 720, "since": 360}}})
            seat = home.write(".agentkit/state/session-fix-api.json", {"renamed": "parser"})
            libc = ctypes.CDLL(None, use_errno=True)
            queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
            self.assertGreaterEqual(queue, 0, os.strerror(ctypes.get_errno()))
            try:
                self.assertGreaterEqual(
                    libc.inotify_add_watch(queue, os.fsencode(seat), IN_OPEN | IN_CLOSE), 0,
                    os.strerror(ctypes.get_errno()))
                done = home.ak("run", "status")
                events = b""
                while True:
                    try:
                        events += os.read(queue, 1 << 16)
                    except BlockingIOError:
                        break
            finally:
                os.close(queue)
        opens, at = 0, 0
        while at < len(events):
            _, mask, _, size = EVENT.unpack_from(events, at)
            self.assertFalse(mask & IN_Q_OVERFLOW)
            opens += bool(mask & IN_OPEN)
            at += EVENT.size + size
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual([line for line in done.out.splitlines()
                          if line.startswith("seats holding ")],
                         ["seats holding 0.5 of a core or more: parser 9m"])
        self.assertEqual(opens, 1)


if __name__ == "__main__":
    unittest.main()
