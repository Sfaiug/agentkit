"""A seat renamed while `ak run status` reads who holds a core
(tests/test_key_a_seat_holding_a_core_shows_in_status.py) is named once, with the longest of its
scopes, not under both names.

Black-box: `watch.json` names scopes of one launch name and its state file is a regular file (a
named pipe is refused without waiting by `config.read_regular`), watched with inotify for opens
and closes.  Two scopes open a rename pointer once, and open a corrupt state file (which no
per-pass cache retains) no more often than one scope does, so `ak run status` resolves each launch
name once and no rename between its scopes can show both names.  No wait is real.  Scopes of two
launch names are not covered: the owner accepted that one (`cores.holding`).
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
ONE = {"seat_cores": {
    "agentkit-seat-fix-api-89abcdef.scope": {"at": 720, "since": 180}}}
TWO = {"seat_cores": {
    **ONE["seat_cores"],
    "agentkit-seat-fix-api-0123abcd.scope": {"at": 720, "since": 360}}}


class ACoreHolderRenamedMeanwhile(unittest.TestCase):
    def opens(self, scopes, record, expected):
        with Home() as home:
            home.write(".agentkit/state/watch.json", scopes)
            seat = home.write(".agentkit/state/session-fix-api.json", record)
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
                         [f"seats holding 0.5 of a core or more: {expected}"])
        self.assertGreater(opens, 0)
        return opens

    def test_two_scopes_of_one_seat_renamed_between_them_are_one_row(self):
        self.assertEqual(self.opens(TWO, {"renamed": "parser"}, "parser 9m"), 1)
        alone = self.opens(ONE, "{", "fix-api 9m")
        self.assertEqual(self.opens(TWO, "{", "fix-api 9m"), alone)


if __name__ == "__main__":
    unittest.main()
