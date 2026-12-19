"""A shared list of runs belongs to the directory opened, even when a link switches back."""

from functools import partial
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
from agentkit import config, open_runs, parsed, record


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

                def changing(path):
                    scanned = scan(path)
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

    def test_interrupted_listing_releases_its_reader_at_every_lock_entry(self):
        listing = open_runs._listed(False)
        for full in (False, True):
            with patch.object(parsed, "_LOCK") as lock:
                self.assertEqual(open_runs._listed(full), listing)
            for at in range(lock.__enter__.call_count):
                with patch.object(parsed, "_LOCK") as lock, self.assertRaises(KeyboardInterrupt):
                    lock.__enter__.side_effect = [None] * at + [KeyboardInterrupt, None]
                    open_runs._listed(full)
                self.assertEqual(parsed._LISTINGS, {})
                self.assertEqual(open_runs._listed(False), listing)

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
