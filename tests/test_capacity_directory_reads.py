"""A shared list of runs belongs to the directory opened, even when a link switches back."""

from contextlib import contextmanager
import os
from pathlib import Path
import resource
import signal
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, open_runs, parsed, record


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
        link = self.root / "link"
        link.symlink_to(target)
        link.replace(config.RUNS)

    def warm(self, expected):
        with patch.object(os, "stat", wraps=os.stat) as lookup, \
                patch.object(os, "open", side_effect=AssertionError), \
                patch.object(os, "scandir", side_effect=AssertionError):
            self.assertIs(open_runs._listed(False), expected)
        lookup.assert_called_once_with(config.RUNS)

    def test_link_names_b_at_stat_c_at_open_and_b_again_before_any_recheck(self):
        stat, scandir = os.stat, os.scandir

        def lookup(path):
            info = stat(path)
            self.point(self.c)
            return info

        def scan(path):
            entries = scandir(path)
            self.point(self.b)
            return entries

        with patch.object(os, "stat", side_effect=lookup) as calls, \
                patch.object(os, "scandir", scan):
            opened = open_runs._listed(False)
        calls.assert_called_once_with(config.RUNS)
        self.assertEqual(opened, [str(config.RUNS / "check")])
        self.assertEqual(parsed.kept(config.RUNS, record.run_paths)[0], parsed._stamp(self.c.stat()))
        current = open_runs._listed(False)
        self.assertEqual(current, [str(config.RUNS / "build")])
        self.warm(current)

    def after_scan(self, action):
        scandir = os.scandir

        @contextmanager
        def scan(path):
            with scandir(path) as entries:
                yield entries
            with patch.object(os, "scandir", scandir):
                action()

        return patch.object(os, "scandir", scan)

    def test_matching_refresh_wins_even_with_a_hit_on_the_previous_directory(self):
        a = self.root / "a"
        a.mkdir()
        self.point(a)
        earlier = open_runs._listed(False)
        self.point(self.b)
        (self.b / "alias").symlink_to(self.root / "target")
        peer = []

        def confirm():
            self.point(a)
            self.assertIs(open_runs._listed(False), earlier)
            self.point(self.b)

        def refresh():
            (self.root / "target").mkdir()
            with self.after_scan(confirm):
                peer.append(open_runs._listed(False))

        with self.after_scan(refresh):
            result = open_runs._listed(False)
        self.assertIs(result, peer[0])
        self.assertEqual(result, [str(config.RUNS / name) for name in ("alias", "build")])
        self.warm(result)

    def test_failed_stat_forgets_only_an_unconfirmed_listing(self):
        original = os.stat

        def fail(path):
            with patch.object(os, "stat", original):
                self.assertIs(open_runs._listed(False), listing)
            raise PermissionError

        listing = open_runs._listed(False)
        with patch.object(os, "stat", fail):
            self.assertEqual(open_runs._listed(False), [])
        self.warm(listing)
        with patch.object(os, "stat", side_effect=PermissionError):
            self.assertEqual(open_runs._listed(False), [])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))

    def test_older_scan_cannot_displace_a_concurrent_listing(self):
        peer = []

        def publish():
            self.point(self.c)
            peer.append(open_runs._listed(False))

        with self.after_scan(publish):
            older = open_runs._listed(False)
        self.assertEqual(older, [str(config.RUNS / "build")])
        self.assertEqual(peer[0], [str(config.RUNS / "check")])
        self.warm(peer[0])

    def test_run_added_during_scan_leaves_no_listing_to_reuse(self):
        def add():
            (self.b / "another").mkdir()
            os.utime(self.b, (1, 1))

        with self.after_scan(add):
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

    def test_scan_errors_are_retried(self):
        with patch.object(os, "scandir", side_effect=PermissionError):
            self.assertEqual(open_runs._listed(False), [])
        self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])

    def test_interrupted_scan_preserves_signal_handlers_and_closes_the_directory(self):
        def deadline(*_):
            raise TimeoutError

        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, deadline))
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

        original = os.open

        def interrupt(*args):
            fd = original(*args)
            opened.append(fd)
            signal.raise_signal(number)
            return fd

        for number in (signal.SIGINT, signal.SIGALRM):
            opened = []
            with self.subTest(number), patch.object(os, "open", interrupt), \
                    patch.object(signal, "signal", side_effect=AssertionError):
                if number == signal.SIGINT:
                    with self.assertRaises(KeyboardInterrupt):
                        open_runs._listed(True)
                else:
                    self.assertEqual(open_runs._listed(True), [])
                self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, set()), mask)
                with self.assertRaises(OSError):
                    os.fstat(opened[0])

    def test_one_free_descriptor_still_lists_runs_without_caching(self):
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        free = os.open(os.devnull, os.O_RDONLY)
        os.close(free)
        resource.setrlimit(resource.RLIMIT_NOFILE, (free + 1, limits[1]))
        try:
            listed = open_runs._listed(True)
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        self.assertEqual(listed, [str(config.RUNS / "build")])
        self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))

    def test_unverified_listing_is_returned_but_never_kept(self):
        for unavailable in (patch.object(open_runs, "_SCAN_FD", False),
                            patch.object(os, "fstat", side_effect=OSError),
                            patch.object(os, "fstat", side_effect=[self.b.stat(), OSError])):
            with unavailable:
                self.assertEqual(open_runs._listed(False), [str(config.RUNS / "build")])
            self.assertIsNone(parsed.kept(config.RUNS, record.run_paths))


if __name__ == "__main__":
    unittest.main(verbosity=2)
