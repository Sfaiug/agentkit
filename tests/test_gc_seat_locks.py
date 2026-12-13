"""A forgotten seat and a new writer under its name still share one lock across collection."""

import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import config, gc, notify, orch, retention


class SeatLocks(Seats):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(orch, "sessions", return_value=[]))
        self.enterContext(patch.object(gc, "gc_candidates", lambda: gc.stale_seat_files(time.time())))
        self.lock = config.notify_path(SEAT).with_suffix(".lock")
        self.lock.touch()
        os.utime(self.lock, (1, 1))

    def collect(self):
        return gc.gc(lambda _: None)

    def assert_busy(self):
        with notify.session_lock(SEAT, wait=False) as other:
            self.assertIsNone(other)

    def test_collection_skips_a_held_lock_even_when_taken_after_planning(self):
        with notify.session_lock(SEAT):
            orch.forget_seat(SEAT, config.session_record(SEAT))
            self.assertEqual(gc.stale_seat_files(time.time()), [])
            self.assertEqual(self.collect(), [])
            self.assert_busy()
        planned = gc.stale_seat_files(time.time())
        with patch.object(gc, "gc_candidates", return_value=planned), notify.name_lock(SEAT):
            self.assertEqual(self.collect(), [])

        def remove(path):
            self.assert_busy()    # the collector holds it through unlink
            path.unlink()

        with patch.object(retention, "remove", remove):
            self.assertEqual(self.collect(), [str(self.lock)])
        self.assertFalse(self.lock.exists())

    def test_a_writer_that_opened_before_collection_locks_the_new_file(self):
        orch.forget_seat(SEAT, config.session_record(SEAT))
        original = Path.open
        removed = []

        def opening(path, *args, **kwargs):
            handle = original(path, *args, **kwargs)
            if path == self.lock and not removed:
                removed.extend(self.collect())    # after open, before flock
            return handle

        with patch.object(Path, "open", opening), notify.name_lock(SEAT):
            self.assertEqual(removed, [str(self.lock)])
            self.assert_busy()


if __name__ == "__main__":
    unittest.main()
