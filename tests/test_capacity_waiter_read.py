"""Admission and lightweight waiters neither hang nor crash on a snapshot of `.slots.queue`
they cannot use: a FIFO in its place, with or without a writer holding a usable-looking line, or
JSON too deep to parse.  Such a snapshot has the run behind nobody and no offset, and the next
usable one is read as before.  A stamp or entry damaged, too large for a float or for int's digit
limit among them, leaves the offsets of the line's places.  Offline: a temporary queue, the clock
passed in, and an open of the queue that could wait on a FIFO refused, so code that would hang
fails at once instead."""

import functools
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, waiter
from test_a_stale_queue_wakes_one_waiter import AT, LINE, POLL

USABLE = json.dumps({"at": AT, "running": 1, "queue": LINE})
EMPTY = (0.0, 0, [], 0.0, [], {}, 0.0, None)
DEEP = "[" * 100_000 + "]" * 100_000
HUGE = "9" * 4301       # past a float's range and the digits Python turns into an int by default


class WaiterRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-waiter-read-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.queue = Path(tmp.name) / ".slots.queue"
        self.enterContext(patch.object(config, "RUNS", self.queue.parent))
        real = os.open

        def nonblocking(path, flags, *args, **kwargs):
            # Opened blocking, a FIFO waits for a writer, and its read for that writer to close.
            if os.fspath(path) == str(self.queue) and self.queue.is_fifo() \
                    and not flags & os.O_NONBLOCK:
                raise AssertionError("a FIFO in the queue's place opened blocking")
            return real(path, flags, *args, **kwargs)
        self.enterContext(patch.object(os, "open", nonblocking))
        for name in ("builtins.open", "io.open"):      # pathlib opens through io.open
            self.enterContext(patch(name, functools.partial(open, opener=nonblocking)))

    def write(self, text):
        self.queue.unlink(missing_ok=True)
        self.queue.write_text(text, encoding="utf-8")

    def fifo(self, held=None):
        """A FIFO in the queue's place, holding `held` from a writer that keeps it open."""
        self.queue.unlink(missing_ok=True)
        os.mkfifo(self.queue)
        if held:
            writer = os.open(self.queue, os.O_RDWR | os.O_NONBLOCK)
            self.addCleanup(os.close, writer)
            os.write(writer, held.encode())

    def reads(self, run_id=LINE[1]):
        return (waiter.behind_first(self.queue, run_id, lambda: AT, POLL),
                waiter.offset(self.queue, run_id, POLL))

    def test_a_refresh_at_open_keeps_the_third_run_waiting(self):
        self.write(USABLE)
        replacement = self.queue.with_suffix(".tmp")
        replacement.write_text(json.dumps({"at": AT + 0.001, "queue": LINE}))

        def refresh(*args, real_open=open, **kwargs):
            clock.return_value += 0.001
            replacement.replace(self.queue)
            return real_open(*args, **kwargs)

        with patch.object(gate.time, "time", return_value=AT) as clock:
            with patch("builtins.open", refresh):
                self.assertTrue(gate.behind_first(LINE[2]))
            clock.return_value = AT
            self.assertFalse(gate.behind_first(LINE[2]))  # genuinely ahead of the clock

    def test_an_unusable_snapshot_is_read_as_none_until_a_usable_one_replaces_it(self):
        for name, unusable in (
                ("missing", lambda: self.queue.unlink(missing_ok=True)),
                ("fifo", self.fifo),
                ("fifo with a writer", lambda: self.fifo(held=USABLE)),
                ("deep", lambda: self.write(f'{{"at": {AT}, "queue": {DEEP}}}'))):
            with self.subTest(name):
                unusable()
                self.assertEqual(self.reads(), (False, None))
                self.assertEqual(gate.slot_queue(), EMPTY)
                self.write(USABLE)
                self.assertEqual(self.reads(), (True, POLL / len(LINE)))
                self.assertEqual(gate.slot_queue()[:3], (AT, 1, LINE))

    def test_a_damaged_stamp_or_entry_leaves_the_line_and_its_offsets(self):
        ids = ", ".join(map(json.dumps, LINE))
        for name, at, entry, took in (
                ("ordinary", AT, 0, 0), ("entry past int's digits", AT, HUGE, 0),
                ("took past int's digits", AT, 0, HUGE), ("stamp past a float", 10**340, 0, 0),
                ("stamp past int's digits", HUGE, 0, 0), ("stamp a word", '"soon"', 0, 0),
                ("stamp null", "null", 0, 0)):
            with self.subTest(name):
                self.write(f'{{"at": {at}, "running": 1, "queue": [{ids}, 12, null, {entry}], '
                           f'"took": [{took}]}}')
                if at != AT:
                    self.assertEqual(gate.slot_queue(), EMPTY)
                self.assertEqual([self.reads(run_id) for run_id in LINE],     # 3 entries more
                                 [(0 < place and at == AT, POLL * place / (len(LINE) + 3))
                                  for place in range(len(LINE))])


if __name__ == "__main__":
    unittest.main()
