"""A forgotten seat and a new writer under its name still share one lock across collection."""

import fcntl
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import config, gc, notify, orch, plan, watch


class SeatLocks(Seats):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(orch, "sessions", return_value=[]))
        self.enterContext(patch.object(gc, "gc_candidates", lambda **_kw: gc.stale_seat_files(time.time())))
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

        unlink = Path.unlink

        def remove(path, **kwargs):
            if path == self.lock:
                self.assert_busy()    # the collector holds it through unlink
            unlink(path, **kwargs)

        with patch.object(Path, "unlink", remove):
            self.assertEqual(self.collect(), [str(self.lock)])
        self.assertFalse(self.lock.exists())

    def test_a_write_only_lock_goes_once_idle(self):
        self.lock.chmod(0o200)
        with notify.name_lock(SEAT):
            orch.forget_seat(SEAT, config.session_record(SEAT))
            self.assertEqual(self.collect(), [])
        self.assertEqual(self.collect(), [str(self.lock)])

    def test_forget_leaves_the_publishers_lock_for_collection(self):
        path = config.seat_state_path(SEAT).with_suffix(".announce")
        with watch.announcing(SEAT):
            os.utime(path, (1, 1))
            orch.forget_seat(SEAT, config.session_record(SEAT))
            self.assertEqual(self.collect(), [str(self.lock)])
            self.assertTrue(path.exists())
        self.assertEqual(self.collect(), [str(path)])

    def test_a_rename_cannot_move_a_held_verification_lock_under_the_unlink(self):
        target = "acme-renamed"
        dest = config.seat_file("verify", target)
        dest.touch()
        os.utime(dest, (1, 1))
        unlink, flock = Path.unlink, fcntl.flock

        def remove(path, **kwargs):
            if path == dest:
                # Try the rename at the unlink without waiting on this thread's own lock.
                with patch.object(fcntl, "flock", lambda fd, op: flock(fd, op | fcntl.LOCK_NB)):
                    self.assertRaises(BlockingIOError, orch.rename, SEAT, target)
            unlink(path, **kwargs)

        with plan.verifying(SEAT), patch.object(orch, "tmux_out", return_value=(0, "")):
            with patch.object(Path, "unlink", remove):
                self.assertEqual(self.collect(), [str(dest)])
            self.assertEqual(orch.rename(SEAT, target), target)
            with plan.verifying(target, wait=False) as second:
                self.assertFalse(second)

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
