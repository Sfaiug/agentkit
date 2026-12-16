"""A shared run record belongs to the file opened, even across an atomic replacement."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, menu, parsed, record


class RecordStamp(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.directory = config.RUNS / "fix-api"
        self.directory.mkdir()
        self.path = self.directory / "run.json"
        self.replacement = self.directory / "run.tmp"
        self.old = {"state": "running"}
        self.new = {"state": "pass", "round": 2}
        self.path.write_text(json.dumps(self.old))
        os.utime(self.path, (1, 1))
        self.replacement.write_text(json.dumps(self.new))
        self.addCleanup(parsed.forget, self.path, record._state)

    @contextmanager
    def swap(self, *, before):
        original = Path.open

        def opening(path, *args, **kwargs):
            if path != self.path:
                return original(path, *args, **kwargs)
            if before:
                self.replacement.replace(path)
            source = original(path, *args, **kwargs)
            if not before:
                self.replacement.replace(path)
            self.opened = os.fstat(source.fileno())
            return source

        with patch.object(Path, "open", opening):
            yield

    def read(self, opens=1, initial=None):
        # A second lookup could fail, or describe a third file entirely.
        stat = initial or self.path.stat()
        with patch.object(os, "stat", side_effect=[stat, OSError()]) as lookup, parses() as names:
            state = record.read_state(self.directory, shared=True)
        lookup.assert_called_once_with(self.path)
        self.assertEqual(names, [self.directory.name] * opens)
        return state

    def check_stamp(self, state, info):
        stamp, kept = parsed.kept(self.path, record._state)
        self.assertIs(kept, state)
        self.assertEqual(stamp, (info.st_dev, info.st_ino, info.st_mtime_ns,
                                 info.st_ctime_ns, info.st_size))
        self.assertEqual(parsed.written(self.path, record._state, state), info.st_mtime_ns)

    def test_swap_before_open_keeps_the_replacement_on_the_first_read(self):
        with self.swap(before=True):
            state = self.read()
        self.assertEqual(state, self.new)
        self.check_stamp(state, self.path.stat())
        self.assertIs(parsed.current(self.path, record._state), state)
        self.assertIs(self.read(opens=0), state)

        # The census and the decision to revisit a recently written ending use this same read.
        with parses() as names, patch.object(parsed.time, "time_ns",
                                            return_value=self.opened.st_mtime_ns + 10**9):
            self.assertIs(dict(menu.run_records(rest_may_lag=True))[self.directory], state)
        self.assertEqual(names, [])
        census = menu._RUN_RECORDS
        self.addCleanup(census.close)
        self.assertEqual(census.saved[self.directory.name], parsed.kept(self.path, record._state)[0])
        self.assertIn(self.directory, census.reader.open)

    def test_swap_after_open_cannot_give_old_bytes_the_new_stamp(self):
        with self.swap(before=False):
            state = self.read()
        self.assertEqual(state, self.old)
        self.check_stamp(state, self.opened)
        self.assertIsNone(parsed.current(self.path, record._state))
        new = self.read()
        self.assertEqual(new, self.new)
        self.check_stamp(new, self.path.stat())
        self.assertIs(self.read(opens=0), new)

    def test_failed_fstat_preserves_the_read_without_guessing_a_stamp(self):
        with patch.object(os, "fstat", side_effect=OSError):
            state = self.read()
        self.assertEqual(state, self.old)
        self.assertIsNone(parsed.kept(self.path, record._state))
        self.assertIsNone(parsed.written(self.path, record._state, state))
        self.check_stamp(self.read(), self.path.stat())

    def test_a_fresh_replacement_is_read_again_even_if_the_original_was_old(self):
        info = self.path.stat()
        # Age just the original by one second, even on a filesystem that gave both the same tick.
        old = os.stat_result(info, {"st_mtime_ns": info.st_mtime_ns,
                                    "st_ctime_ns": info.st_ctime_ns - 10**9})
        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", return_value=info.st_ctime_ns):
            with self.swap(before=True):
                state = self.read(initial=old)
            self.assertEqual(state, self.new)
            self.assertIsNone(parsed.kept(self.path, record._state))
            self.assertIsNone(parsed.written(self.path, record._state, state))
            self.assertIsNot(self.read(), state)

    def test_unshared_reads_leave_the_shared_record_alone(self):
        state = self.read()
        with parses() as names:
            private = record.read_state(self.directory)
        self.assertEqual(names, [self.directory.name])
        self.assertEqual(private, state)
        self.assertIsNot(private, state)
        self.assertIs(self.read(opens=0), state)

    def test_failed_path_stat_forgets_even_an_imported_hit(self):
        parsed.keep(self.path, record._state, parsed._stamp(self.path.stat()), self.old)
        self.assertIs(self.read(opens=0), self.old)
        with patch.object(os, "stat", side_effect=OSError), parses() as names:
            self.assertIsNone(record.read_state(self.directory, shared=True))
        self.assertEqual(names, [])
        self.assertIsNone(parsed.kept(self.path, record._state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
