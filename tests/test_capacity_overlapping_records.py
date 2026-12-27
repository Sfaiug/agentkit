"""Overlapping shared record reads preserve newer measurements and share identical ones."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox, parses
from agentkit import config, open_runs, parsed, record


class RecordReads(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.directory = config.RUNS / "fix-api"
        self.directory.mkdir()
        self.old, self.new = {"state": "running"}, {"state": "pass", "round": 2}
        self.path = self.write("run.json", self.old, 1)
        self.replacement = self.write("run.tmp", self.new, 2)
        self.addCleanup(self.forget)

    def write(self, name, payload, mtime):
        path = self.directory / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
        os.utime(path, (mtime, mtime))
        return path

    def shared(self):
        return record.read_state(self.directory, shared=True)

    def keep(self, stamp, state):
        parsed.keep(self.path, record._state, stamp, state)

    def forget(self):
        parsed.forget(self.path, record._state)

    def read(self, *, opens=1, stats=1):
        with self.on_stat() as calls, parses() as names:
            state = self.shared()
        self.assertEqual((len(calls), names), (stats, [self.directory.name] * opens))
        return state

    @contextmanager
    def on_open(self, action):
        original, armed = Path.open, True

        def opening(path, *args, **kwargs):
            nonlocal armed
            source = original(path, *args, **kwargs)
            if armed and path == self.path:
                armed = False
                action()
            return source

        with patch.object(Path, "open", opening):
            yield

    @contextmanager
    def on_stat(self, action=None):
        original, armed, calls = os.stat, action is not None, []

        def lookup(path, *args, **kwargs):
            nonlocal armed
            if os.fspath(path) == os.fspath(self.path):
                calls.append(path)
                if armed:
                    armed = False
                    return action(lambda: original(path, *args, **kwargs))
            return original(path, *args, **kwargs)

        with patch.object(os, "stat", lookup):
            yield calls

    def fail_after(self, step):
        def act(_lookup):
            step()
            raise FileNotFoundError(self.path)
        return act

    def check_kept(self, state, info):
        stamp, kept = parsed.kept(self.path, record._state)
        self.assertIs(kept, state)
        self.assertEqual(stamp, parsed._stamp(info))
        self.assertEqual(parsed.written(self.path, record._state, state), info.st_mtime_ns)


class OverlappingRecords(RecordReads):
    def test_paused_reader_with_old_descriptor_preserves_newer_read(self):
        newer = []
        with self.on_stat() as stats, parses() as names, self.on_open(
                lambda: (self.replacement.replace(self.path), newer.append(self.shared()))):
            older = self.shared()
        self.assertEqual((len(stats), names), (2, [self.directory.name] * 2))
        self.assertEqual((older, newer[0]), (self.old, self.new))
        self.check_kept(newer[0], self.path.stat())
        self.assertIsNone(parsed.written(self.path, record._state, older))
        self.assertIs(parsed.current(self.path, record._state), newer[0])
        self.assertIs(self.read(opens=0), newer[0])

    def test_identical_overlapping_reads_share_object_and_written(self):
        self.replacement.replace(self.path)
        info, peer = self.path.stat(), []
        with self.on_stat() as stats, parses() as names, self.on_open(
                lambda: peer.append(self.shared())):
            first = self.shared()
        self.assertEqual((len(stats), names), (2, [self.directory.name] * 2))
        self.assertIs(first, peer[0])
        self.check_kept(first, info)
        self.assertFalse(open_runs._open(self.directory, first))
        self.assertIs(self.read(opens=0), first)

        # Readers straddling the freshness cutoff still share the published object.
        self.forget()
        mature, peer2 = info.st_ctime_ns + 10**9, []

        def sample_before_cutoff():
            with patch.object(parsed.time, "time_ns", return_value=mature):
                peer2.append(self.shared())
            return mature - 1

        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", sample_before_cutoff):
            delayed = self.shared()
        self.assertIs(delayed, peer2[0])
        self.check_kept(delayed, info)
        with patch.object(open_runs.time, "time_ns", return_value=mature + open_runs.WRITTEN):
            self.assertFalse(open_runs._open(self.directory, delayed))

    def test_late_stat_failure_preserves_newer_replacement_and_census_hint(self):
        self.read()
        newer = []
        with parses() as names, self.on_stat(self.fail_after(
                lambda: (self.replacement.replace(self.path), newer.append(self.shared())))) as stats:
            self.assertIsNone(self.shared())
        self.assertEqual((len(stats), names), (2, [self.directory.name]))
        self.check_kept(newer[0], self.path.stat())
        self.assertIs(parsed.current(self.path, record._state), newer[0])
        self.assertIs(self.read(opens=0), newer[0])

        # A delayed failed stat also preserves a newer census import it never owned.
        self.forget()
        self.keep(parsed._stamp(self.path.stat()), {"state": "running"})
        imported = {"state": "pass", "round": 3}
        fresh = self.write("run.new", imported, 3)

        def fail_after_import(lookup):
            fresh.replace(self.path)
            self.forget()
            self.keep(parsed._stamp(lookup()), imported)
            raise FileNotFoundError(self.path)

        with self.on_stat(fail_after_import):
            self.assertIsNone(self.shared())
        self.assertIs(self.read(opens=0), imported)
        self.check_kept(imported, self.path.stat())

    def test_confirmed_store_fills_empty_cache_after_concurrent_forget(self):
        self.read()
        self.replacement.replace(self.path)
        with parses() as names, self.on_open(
                lambda: (self.forget(), self.assertIsNone(parsed.kept(self.path, record._state)))):
            state = self.shared()
        self.assertEqual((names, state), ([self.directory.name], self.new))
        self.check_kept(state, self.path.stat())
        self.assertIs(self.read(opens=0), state)

    def test_imported_hint_matches_without_open_and_cannot_block_replacement(self):
        old_stamp = parsed._stamp(self.path.stat())
        # A matching import arriving during stat avoids opening and preserves the object.
        with parses() as names, self.on_stat(
                lambda lookup: (self.keep(old_stamp, self.old), lookup())[1]) as stats:
            self.assertIs(self.shared(), self.old)
        self.assertEqual((len(stats), names), (1, []))
        self.check_kept(self.old, self.path.stat())

        # Once confirmed by a read, a delayed failed stat cannot evict the imported object.
        self.forget()
        self.keep(old_stamp, self.old)
        confirmed = []
        with parses() as names, self.on_stat(self.fail_after(lambda: confirmed.append(self.shared()))):
            self.assertIsNone(self.shared())
        self.assertEqual(names, [])
        self.assertIs(confirmed[0], self.old)
        self.check_kept(self.old, self.path.stat())

        # A stale hint arriving during the first stat or open cannot block a measured replacement.
        self.replacement.replace(self.path)
        new_info = self.path.stat()
        for hook in (lambda: self.on_stat(lambda f: (self.keep(old_stamp, self.old), f())[1]),
                     lambda: self.on_open(lambda: self.keep(old_stamp, self.old))):
            self.forget()
            with parses() as names, hook():
                seen = self.shared()
            self.assertEqual((names, seen), ([self.directory.name], self.new))
            self.check_kept(seen, new_info)
        self.assertIs(self.read(opens=0), seen)

    def test_symlink_switching_back_to_original_target_rejects_stale_reader(self):
        target_a = self.path.replace(self.directory / "a.json")
        target_b = self.replacement.replace(self.directory / "b.json")
        info_a, returned_a = target_a.stat(), []
        self.path.symlink_to(target_a)
        self.check_kept(self.read(), info_a)

        def switch_to(target):
            link = self.directory / "run.link"
            link.symlink_to(target)
            link.replace(self.path)

        switch_to(target_b)

        def advance_and_switch_back():
            self.assertEqual(self.shared(), self.new)
            switch_to(target_a)
            # Returning to an older target replaces B and rejects the paused B reader.
            returned_a.append(self.shared())
            self.check_kept(returned_a[0], info_a)

        with self.on_stat() as stats, parses() as names, self.on_open(advance_and_switch_back):
            paused_b = self.shared()
        self.assertEqual((len(stats), names), (3, [self.directory.name] * 3))
        self.assertEqual((paused_b, returned_a[0]), (self.new, self.old))
        self.check_kept(returned_a[0], info_a)
        self.assertIsNone(parsed.written(self.path, record._state, paused_b))
        self.assertIs(parsed.current(self.path, record._state), returned_a[0])
        self.assertIs(self.read(opens=0), returned_a[0])

    def test_recovery_from_failed_open_freshness_absent_path_and_malformed_record(self):
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertIsNone(self.shared())
        self.assertIsNone(parsed.kept(self.path, record._state))
        self.check_kept(self.read(), self.path.stat())
        self.write("bad.tmp", "{not-json", 4).replace(self.path)
        self.assertIsNone(self.read())
        self.assertIsNone(parsed.current(self.path, record._state))
        self.replacement.replace(self.path)
        self.check_kept(self.read(), self.path.stat())
        self.path.unlink()
        self.assertIsNone(self.read(opens=0))
        self.assertIsNone(parsed.kept(self.path, record._state))
        info = self.write("run.json", self.old, 5).stat()
        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", return_value=info.st_ctime_ns):
            fresh = self.read()
            self.assertEqual(fresh, self.old)
            self.assertIsNone(parsed.kept(self.path, record._state))
            self.assertIsNone(parsed.written(self.path, record._state, fresh))
        self.check_kept(self.read(), info)


if __name__ == "__main__":
    unittest.main(verbosity=2)
