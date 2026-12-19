"""A shared list of runs belongs to the directory opened, even when a link switches back."""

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

    def test_older_scan_cannot_displace_a_concurrent_listing(self):
        def publish(_):
            self.point(self.c)
            self.peer = open_runs._listed(False)

        with after("scandir", publish):
            older = open_runs._listed(False)
        self.assertEqual(older, [str(config.RUNS / "build")])
        self.assertEqual(self.peer, [str(config.RUNS / "check")])
        self.warm(self.peer)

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
