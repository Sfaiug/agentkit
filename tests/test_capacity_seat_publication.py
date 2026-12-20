"""A burst of a run's bar updates (`handback.publish_seat`) waiting on one seat takes one fresh
reading: a publisher already waiting for the name covers every later one, and leaves the line
before it reads, so a move during its read or announcement, failed or not, gets a turn of its
own.  Another seat's never waits on it; nothing else holding the seat's files, or a name as
long as its lock allows, a disk refusing its mark, its place or the place's close, a state
directory that lost its mode, before or after the name is held, or one descriptor left, keeps one
back, and cleanup
removing them reads none twice.  Real locks; events, not time,
order each step.
"""

from contextlib import ExitStack, contextmanager
import errno
import os
import resource
import sys
import threading
from pathlib import Path
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, handback, notify, orch, watch


class CapacitySeatPublication(Sandbox):
    def setUp(self):
        super().setUp()
        self.moves = 0                 # the run's moves so far, each made before it publishes
        self.announced = []            # (seat, moves it read) per announcement
        # the test's own thread publishes too, but never counts as one of a burst's publishers
        self.arrivals, self.arrived = {threading.current_thread()}, threading.Semaphore(0)
        self.announcing, self.gate = threading.Event(), threading.Event()
        self.blocked, self.fails, self.threads = [], False, []
        self.seats = [{"name": "fix-api"}, {"name": "parse-api"}]
        self.hold = notify.name_lock   # the name held from outside, as a rename holds it

        def name_lock(name, wait=True):
            self.arrive()
            return self.hold(name, wait)

        def announce(seat, **_kw):
            self.announced.append((seat["name"], self.moves))
            if seat["name"] in self.blocked:
                self.blocked.remove(seat["name"])
                self.announcing.set()
                self.gate.wait()
                if self.fails:
                    raise RuntimeError("tmux went away")

        for patcher in (patch.object(notify, "name_lock", name_lock),
                        patch.object(watch, "announce_state", side_effect=announce),
                        patch.object(orch, "sessions", side_effect=lambda: self.seats)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.gate.set)

    def arrive(self):
        """Once per publisher: it waits for the name, or it has returned."""
        if threading.current_thread() not in self.arrivals:
            self.arrivals.add(threading.current_thread())
            self.arrived.release()

    def publish(self):
        try:
            handback.publish_seat("fix-api")
        except RuntimeError:
            pass       # the failed announcement
        self.arrive()

    def burst(self, n=4):
        """n moves of fix-api's run, each publishing; back once every publisher waits or left."""
        for _ in range(n):
            self.moves += 1
            thread = threading.Thread(target=self.publish, daemon=True)
            self.threads.append(thread)
            thread.start()
        for _ in range(n):
            self.arrived.acquire()

    def two_bursts(self):
        self.blocked.append("fix-api")
        with self.hold("fix-api"):
            self.burst()
            handback.publish_seat("parse-api")
        self.announcing.wait()
        self.burst()
        self.gate.set()
        for thread in self.threads:
            thread.join()
        self.moves += 1
        handback.publish_seat("fix-api")
        self.assertEqual(self.announced, [("parse-api", 4), ("fix-api", 4), ("fix-api", 8),
                                          ("fix-api", 9)])

    def test_each_burst_takes_one_reading_of_every_move_before_its_turn(self):
        self.two_bursts()

    def test_a_failed_announcement_leaves_the_moves_during_it_their_own_turn(self):
        self.fails = True
        self.two_bursts()

    def test_the_collector_testing_the_seats_lock_files_holds_no_publication_back(self):
        handback.publish_seat("fix-api")       # every file a publication takes, made
        with ExitStack() as tested:
            for path in config.STATE.glob("*-fix-api.*"):
                if path.suffix in config.SEAT_LOCK_SUFFIXES:
                    self.assertTrue(tested.enter_context(config.seat_file_lock(path, wait=False)))
            self.burst(1)
        self.threads[0].join()
        self.assertEqual(self.announced, [("fix-api", 0), ("fix-api", 1)])

    def test_cleanup_removing_the_seats_files_under_a_waiting_burst_leaves_one_reading(self):
        with self.hold("fix-api"):
            self.burst(1)
            for path in config.STATE.glob("*-fix-api.*"):
                if path.suffix not in config.SEAT_LOCK_SUFFIXES:
                    path.unlink()      # as a seat's stop and the collector take all but its locks
            self.burst(1)
        for thread in self.threads:
            thread.join()
        self.assertEqual(self.announced, [("fix-api", 2)])

    def test_a_disk_refusing_the_mark_or_a_state_that_lost_its_mode_still_publishes(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        for refused in (patch.object(os, "truncate", side_effect=full),
                        patch.object(Path, "write_bytes", side_effect=full)):
            with refused:
                handback.publish_seat("fix-api")
        config.STATE.chmod(0o400)
        handback.publish_seat("fix-api")
        hold = self.hold

        @contextmanager
        def losing_mode(name, wait=True):
            with hold(name, wait) as held:
                config.STATE.chmod(0o400)      # past `config.ensure_dirs`, which restores it
                try:
                    yield held
                finally:
                    config.STATE.chmod(0o700)
        self.hold = losing_mode
        handback.publish_seat("fix-api")
        self.assertEqual(self.announced, [("fix-api", 0)] * 4)

    def test_a_disk_refusing_the_place_or_its_close_or_one_descriptor_left_still_publishes(self):
        handback.publish_seat("fix-api")       # every file a publication takes, made
        for path in config.STATE.glob("*-fix-api.*"):
            if path.suffix not in config.SEAT_LOCK_SUFFIXES:
                path.unlink()      # as a seat's stop and the collector take all but its locks
        opened, hold = Path.open, self.hold

        def full(path, *args, **kw):
            if not path.exists():
                raise OSError(errno.ENOSPC, "No space left on device")
            return opened(path, *args, **kw)

        @contextmanager
        def refusing_close(path, *args, **kw):
            with opened(path, *args, **kw) as handle:
                yield handle
            if path.suffix not in config.SEAT_LOCK_SUFFIXES:
                raise OSError(errno.EIO, "Input/output error")

        @contextmanager
        def alone(name, wait=True):
            with hold(name, wait=False) as free:
                self.assertTrue(free)          # nobody else here: a wait would be on itself
                yield free
        with patch.object(Path, "open", full):
            handback.publish_seat("fix-api")
        free = os.open(os.devnull, os.O_RDONLY)    # the lowest free descriptor: the last allowed
        os.close(free)
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (free + 1, limits[1]))
        try:
            handback.publish_seat("fix-api")
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        self.hold = alone
        with patch.object(Path, "open", refusing_close):
            handback.publish_seat("fix-api")
        self.assertEqual(self.announced, [("fix-api", 0)] * 4)

    def test_a_name_as_long_as_its_lock_allows_is_published(self):
        lock = config.notify_path("a").with_suffix(".lock").name     # `notify.name_lock`'s
        name = "a" * (os.pathconf(config.STATE, "PC_NAME_MAX") + 1 - len(lock))
        self.seats.append({"name": name})
        handback.publish_seat(name)
        self.assertEqual(self.announced, [(name, 0)])


if __name__ == "__main__":
    unittest.main()
