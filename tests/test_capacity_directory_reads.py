"""A shared list of runs belongs to the directory opened, even when a link switches back."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
import gc
from itertools import count, product
import os
from pathlib import Path
import resource
import signal
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import behind, config, deliver, open_runs, parsed, record


def after(name, action):
    original = getattr(os, name)

    def call(*args, **kwargs):
        result = original(*args, **kwargs)
        with patch.object(os, name, original):
            action(result)
        return result

    return patch.object(os, name, call)


class DirectoryReads(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.b, self.c = self.root / "b", self.root / "c"
        (self.b / "build").mkdir(parents=True)
        (self.c / "check").mkdir(parents=True)
        config.RUNS.rmdir()
        self.point(self.b)
        self.addCleanup(parsed.forget, config.RUNS, record.run_paths)

    def point(self, target):
        config.RUNS.unlink(missing_ok=True)
        config.RUNS.symlink_to(target)

    def warm(self, expected):
        with patch.object(os, "stat", wraps=os.stat) as lookup, \
                patch.object(os, "open", side_effect=AssertionError), \
                patch.object(os, "scandir", side_effect=AssertionError):
            self.assertIs(open_runs._listed(False), expected)
        lookup.assert_called_once_with(config.RUNS)

    def peer_fails(self, *_):
        with patch.object(os, "stat", side_effect=PermissionError):
            self.assertEqual(open_runs._listed(False), [])

    def confirm_other_directory(self, *_):
        self.point(self.c)
        peer = open_runs._listed(False)
        self.assertEqual(peer, [str(config.RUNS / "check")])
        self.assertIs(open_runs._listed(False), peer)
        self.point(self.b)

    def test_link_names_b_at_stat_c_at_open_and_b_again_before_any_recheck(self):
        with after("stat", lambda _: self.point(self.c)), after("scandir", lambda _: self.point(self.b)):
            opened = open_runs._listed(False)
        self.assertEqual(opened, [str(config.RUNS / "check")])
        self.assertEqual(parsed.kept(config.RUNS, record.run_paths)[0], parsed._stamp(self.c.stat()))
        current = open_runs._listed(False)
        self.assertEqual(current, [str(config.RUNS / "build")])
        self.warm(current)

    def test_a_receipt_scan_of_c_cannot_hide_what_b_owes(self):
        behind.owe(deliver.merge_lock_path("acme", "origin/main"), None, "build")
        with after("stat", lambda _: self.point(self.c)), after("scandir", lambda _: self.point(self.b)):
            self.assertEqual(behind.pending(), {})
        self.assertIn("build", behind.pending())

    def test_matching_refresh_wins_even_with_a_hit_on_the_previous_directory(self):
        a = self.root / "a"
        a.mkdir()
        self.point(a)
        earlier = open_runs._listed(False)
        self.point(self.b)
        (self.b / "alias").symlink_to(self.root / "target")

        def confirm(_):
            self.point(a)
            self.assertIs(open_runs._listed(False), earlier)
            self.point(self.b)

        def refresh(_):
            (self.root / "target").mkdir()
            with after("scandir", confirm):
                self.peer = open_runs._listed(False)
            (self.root / "target").rmdir()

        with after("scandir", refresh):
            result = open_runs._listed(False)
        self.assertIs(result, self.peer)
        self.assertEqual(result, [str(config.RUNS / name) for name in ("alias", "build")])
        self.warm(result)

    def test_invalidated_listing_cannot_answer(self):
        target = self.root / "target"
        (self.b / "alias").symlink_to(target)
        forget = partial(parsed.forget, config.RUNS, record.run_paths)
        full, listing = partial(open_runs._listed, True), partial(open_runs._listed, False)
        invalidations = {"forget": forget, "full listing": full,
                         "listing, then forget": lambda: (listing(), forget()),
                         "failed stat, then forget": lambda: (self.peer_fails(), forget()),
                         "full listing, then failed stat": lambda: (full(), self.peer_fails()),
                         "failed stat, then listing": lambda: (self.peer_fails(), listing()),
                         "failed stat, listing, failed stat":
                             lambda: (self.peer_fails(), listing(), self.peer_fails())}
        for change, names in ((partial(self.point, self.c), ["check"]),
                              (target.mkdir, ["alias", "build"])):
            for how, invalidate in invalidations.items():
                with self.subTest(names=names, how=how):
                    self.point(self.b)
                    if target.exists():
                        target.rmdir()
                    open_runs._listed(True)
                    with after("stat", lambda _: (change(), invalidate())):
                        listed = open_runs._listed(False)
                    self.assertEqual(listed, [str(config.RUNS / name) for name in names])
                    self.warm(listed)

    def test_scan_cannot_keep_a_listing_changed_meanwhile(self):
        target, scan = self.root / "target", open_runs._scan
        (self.b / "alias").symlink_to(target)
        forget = partial(parsed.forget, config.RUNS, record.run_paths)
        listing = partial(open_runs._listed, False)
        changes = {"forget": forget,
                   "listing, then failed stat": lambda: (listing(), self.peer_fails()),
                   "forget, then check": lambda: (forget(), self.confirm_other_directory()),
                   "listing, then check": lambda: (listing(), self.confirm_other_directory())}
        for how, change in changes.items():
            with self.subTest(how):
                if target.exists():
                    target.rmdir()
                self.point(self.c)
                open_runs._listed(True)
                self.point(self.b)

                def changing(path, parse):
                    scanned = scan(path, parse)
                    target.mkdir()
                    with patch.object(open_runs, "_scan", scan):
                        change()
                    return scanned

                with patch.object(open_runs, "_scan", changing):
                    self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])
                self.assertEqual(open_runs._listed(False),
                                 [str(config.RUNS / name) for name in ("alias", "build")])

    def test_scan_answers_for_itself_once_another_directory_is_published(self):
        target, stat = self.root / "target", os.stat
        (self.b / "alias").symlink_to(target)
        open_runs._listed(False)
        self.point(self.c)

        def publish(_):
            target.mkdir()
            self.point(self.c)
            with patch.object(os, "stat", stat):
                open_runs._listed(False)
            self.point(self.b)

        with after("stat", lambda _: self.point(self.b)), after("scandir", publish):
            listed = open_runs._listed(False)
        self.assertEqual(listed, [str(config.RUNS / name) for name in ("alias", "build")])
        self.assertEqual(open_runs._listed(False), listed)

    def test_failed_stat_forgets_only_an_unconfirmed_listing(self):
        def fail(_):
            self.assertIs(open_runs._listed(False), listing)
            raise PermissionError

        listing = open_runs._listed(False)
        with after("stat", fail):
            self.assertEqual(open_runs._listed(False), [])
        self.warm(listing)
        with patch.object(os, "stat", side_effect=PermissionError):
            self.assertEqual(open_runs._listed(False), [])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))
        listing = open_runs._listed(False)
        with after("stat", self.peer_fails):
            self.assertIs(open_runs._listed(False), listing)

    def test_older_scan_cannot_displace_a_concurrent_listing(self):
        def publish(_):
            self.point(self.c)
            self.peer = open_runs._listed(False)

        with after("scandir", publish):
            older = open_runs._listed(False)
        self.assertEqual(older, [str(config.RUNS / "build")])
        self.assertEqual(self.peer, [str(config.RUNS / "check")])
        self.warm(self.peer)

    def test_current_scan_displaces_a_confirmed_listing_of_another_directory(self):
        with after("scandir", self.confirm_other_directory):
            current = open_runs._listed(False)
        self.assertEqual(current, [str(config.RUNS / "build")])
        self.warm(current)

    def test_change_during_scan_leaves_no_listing_to_reuse(self):
        with after("scandir", lambda _: os.utime(self.b, (1, 1))):
            self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))
        self.assertEqual(open_runs._listed(False), record.run_paths(config.RUNS))

    def test_full_read_revisits_links_and_preserves_bytes_and_sort_order(self):
        (self.b / "file").touch()
        (self.b / "alias").symlink_to(self.root / "target")
        os.mkdir(os.path.join(os.fsencode(self.b), b"run-\xff"))
        with patch.object(config, "RUNS", os.fsencode(config.RUNS)):
            self.addCleanup(parsed.forget, config.RUNS, record.run_paths)
            first = open_runs._listed(False)
            self.assertEqual(first, record.run_paths(config.RUNS))
            (self.root / "target").mkdir()
            self.warm(first)
            refreshed = open_runs._listed(True)
            self.assertEqual(refreshed, [os.path.join(config.RUNS, name)
                                         for name in (b"alias", b"build", b"run-\xff")])
            self.warm(refreshed)

    def test_scan_cpu_counts_towards_the_next_full_read(self):
        reader, cpu = open_runs.Reader(), threading.local()
        with after("scandir", lambda _: setattr(cpu, "spent", 0.02)), \
                patch.object(open_runs.time, "thread_time", lambda: getattr(cpu, "spent", 0)), \
                patch.object(open_runs.time, "monotonic", return_value=100):
            reader.read(lambda *_: True, lambda *_: None)
        self.assertEqual(reader.due, 100 + 0.02 / open_runs.SHARE)

    def test_scan_errors_are_retried(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("deadline")), \
                self.assertRaisesRegex(RuntimeError, "deadline"):
            open_runs._listed(False)
        with patch.object(os, "scandir", side_effect=PermissionError):
            self.assertEqual(open_runs._listed(False), [])
        self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])

    def test_repeated_interruptions_release_readers(self):
        listing = open_runs._listed(False)

        def interrupt(*reading):
            self.assertEqual(open_runs._listed(False), listing)
            for times, full in product((1, 2, 5), (False, True)):
                with patch.object(parsed, "_LOCK") as lock:
                    self.assertEqual(open_runs._listed(full), listing)
                for at in range(lock.__enter__.call_count):
                    entries = [None] * at + [KeyboardInterrupt] * times + [None]
                    with self.subTest(reading=bool(reading), times=times, full=full, at=at):
                        with patch.object(parsed, "_LOCK") as lock, self.assertRaises(KeyboardInterrupt):
                            lock.__enter__.side_effect = entries
                            open_runs._listed(full)
                        self.assertEqual(parsed._LISTINGS, set(reading))
                        self.assertEqual(open_runs._listed(False), listing)

        def reading(path):
            (watch,) = parsed._LISTINGS
            interrupt(watch)
            # Full reads still invalidate the active reader.
            self.assertIn(None, watch.changes)
            return open_runs._scan(path)

        interrupt()
        self.assertEqual(open_runs._listed(True, reading), listing)
        self.assertFalse(parsed._LISTINGS)

    def test_cancelled_reader_leaves_even_when_a_profiler_keeps_completed_frames(self):
        frames = []

        def retain(frame, event, arg):
            if event == "return":
                frames.append(frame)

        def reading(path):
            (active,) = parsed._LISTINGS

            def cancel(path):
                (gone,) = parsed._LISTINGS - {active}
                raise KeyboardInterrupt(gone)

            previous = sys.getprofile()
            sys.setprofile(retain)
            try:
                open_runs._listed(False, cancel)
            except KeyboardInterrupt as cancelled:
                (gone,) = cancelled.args
                self.assertEqual(parsed._LISTINGS, {active})
                parsed.forget(path, record.run_paths)
                self.assertEqual(active.changes, {None})
                self.assertFalse(gone.changes)
            else:
                self.fail("cancellation did not reach the caller")
            finally:
                sys.setprofile(previous)
            return open_runs._scan(path)

        self.assertEqual(open_runs._listed(True, reading), [str(config.RUNS / "build")])
        self.assertFalse(parsed._LISTINGS)

    def leave_during_change(self, arm):
        """Check that the other reader sees the change and report whether one left during it."""
        entered, go, left = threading.Semaphore(0), threading.Event(), []

        def held(leaves, path):
            entered.release()
            self.assertTrue(go.wait(10))
            if leaves:
                raise KeyboardInterrupt
            return open_runs._scan(path)

        def leave():
            # A read leaves without the lock this change holds, so the change then waits for it.
            if not left:
                go.set()
                leaving.exception(10)
                left.append((gone in parsed._LISTINGS, set(gone.changes)))

        with ThreadPoolExecutor(2) as pool:
            try:
                leaving = pool.submit(open_runs._listed, False, partial(held, True))
                self.assertTrue(entered.acquire(timeout=10))
                (gone,) = parsed._LISTINGS
                staying = pool.submit(open_runs._listed, False, partial(held, False))
                self.assertTrue(entered.acquire(timeout=10))
                self.assertEqual(len(parsed._LISTINGS), 2)
                with arm(leave):
                    parsed.forget(config.RUNS, record.run_paths)
            finally:
                go.set()
            with self.assertRaises(KeyboardInterrupt):
                leaving.result(10)
            self.assertEqual(staying.result(10), [str(config.RUNS / "build")])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))
        self.assertFalse(parsed._LISTINGS)
        if left:
            registered, changes = left[0]
            self.assertFalse(registered)
            self.assertEqual(gone.changes, changes)   # nothing reached it once it left
        return bool(left)

    def test_a_change_reaches_a_reader_while_another_leaves_at_any_step(self):
        for at in count():
            @contextmanager
            def at_step(leave):
                steps, previous, profile = count(), sys.gettrace(), sys.getprofile()

                def trace(frame, event, arg):
                    # A debugger can pause within a line, even just before a native call.
                    changing = frame.f_code is parsed._changed.__code__
                    if changing:
                        frame.f_trace_opcodes = True
                    if (event == "line" or changing and event in ("opcode", "c_call")) and next(steps) == at:
                        leave()
                    return trace

                sys.settrace(trace)
                sys.setprofile(trace)
                try:
                    yield
                finally:
                    sys.setprofile(profile)
                    sys.settrace(previous)

            if not self.leave_during_change(at_step):
                break

    def test_a_read_leaving_during_a_collection_cannot_break_a_change(self):
        @contextmanager
        def in_a_collection(leave):
            # 3.11 can start a collection inside a C call, such as one copying the registry.
            def collecting(phase, info):
                if phase == "start" and sys._getframe(1).f_code is parsed._changed.__code__:
                    leave()

            thresholds = gc.get_threshold()
            gc.callbacks.append(collecting)
            gc.set_threshold(1)
            try:
                yield
            finally:
                gc.set_threshold(*thresholds)
                gc.callbacks.remove(collecting)

        self.assertTrue(self.leave_during_change(in_a_collection))

    def test_cancelled_cleanup_still_releases_its_reader(self):
        # A trace hook can stop a read at any step, and a caller can keep the traceback.
        listing = open_runs._listed(False)

        def reading(path):
            (active,) = parsed._LISTINGS
            for full in (False, True):
                for at in count():
                    events, previous, kept = count(), sys.gettrace(), None

                    def trace(frame, event, arg):
                        # read and what it calls but _read, whose lock entries come above
                        caller = frame if frame.f_code is parsed.read.__code__ else frame.f_back
                        if (caller is not None and caller.f_code is parsed.read.__code__
                                and frame.f_code is not parsed._read.__code__
                                and next(events) == at):
                            raise KeyboardInterrupt
                        return trace

                    sys.settrace(trace)
                    try:
                        open_runs._listed(full)
                    except KeyboardInterrupt as cancelled:
                        kept = cancelled
                    finally:
                        sys.settrace(previous)
                    with self.subTest(full=full, at=at):
                        self.assertEqual(parsed._LISTINGS, {active})
                    self.assertEqual(open_runs._listed(False), listing)
                    if kept is None:
                        break
            return open_runs._scan(path)

        self.assertEqual(open_runs._listed(True, reading), listing)
        self.assertFalse(parsed._LISTINGS)

    def test_interrupted_scan_preserves_signal_handlers_and_closes_the_directory(self):
        old = signal.signal(signal.SIGALRM, Mock(side_effect=TimeoutError))
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

        def interrupt(fd):
            self.fd = fd
            signal.raise_signal(number)

        for number in (signal.SIGINT, signal.SIGALRM):
            with self.subTest(number), after("open", interrupt), \
                    patch.object(signal, "signal", side_effect=AssertionError):
                if number == signal.SIGINT:
                    with self.assertRaises(KeyboardInterrupt):
                        open_runs._listed(True)
                else:
                    self.assertEqual(open_runs._listed(True), [])
                self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()), mask)
                with self.assertRaises(OSError):
                    os.fstat(self.fd)

    def test_one_free_descriptor_still_lists_runs_without_caching(self):
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        free = os.open(os.devnull, os.O_RDONLY)
        os.close(free)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, limits)
        resource.setrlimit(resource.RLIMIT_NOFILE, (free + 1, limits[1]))
        self.assertEqual(open_runs._listed(True), [str(config.RUNS / "build")])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))

    def test_unverified_listing_is_returned_but_never_kept(self):
        limit = RuntimeError("can't start new thread")
        for unavailable in (patch.object(open_runs, "_SCAN_FD", False),
                            patch.object(threading.Thread, "start", side_effect=limit),
                            patch.object(os, "fstat", side_effect=OSError),
                            patch.object(os, "fstat", side_effect=[self.b.stat(), OSError])):
            with unavailable:
                self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])
            self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))


if __name__ == "__main__":
    unittest.main(verbosity=2)
