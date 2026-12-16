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


class OverlappingRecords(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(parsed, "FRESH", 0))
        self.directory = config.RUNS / "fix-api"
        self.directory.mkdir()
        self.path, self.replacement = self.directory / "run.json", self.directory / "run.tmp"
        self.old, self.new = {"state": "running"}, {"state": "pass", "round": 2}
        self.path.write_text(json.dumps(self.old))
        os.utime(self.path, (1, 1))
        self.replacement.write_text(json.dumps(self.new))
        os.utime(self.replacement, (2, 2))
        self.addCleanup(parsed.forget, self.path, record._state)

    def shared(self):
        return record.read_state(self.directory, shared=True)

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
            if path == self.path:
                calls.append(path)
                if armed:
                    armed = False
                    return action(lambda: original(path, *args, **kwargs))
            return original(path, *args, **kwargs)

        with patch.object(os, "stat", lookup):
            yield calls

    def check_kept(self, state, info):
        stamp, kept = parsed.kept(self.path, record._state)
        self.assertIs(kept, state)
        self.assertEqual(stamp, parsed._stamp(info))
        self.assertEqual(parsed.written(self.path, record._state, state), info.st_mtime_ns)

    def test_paused_reader_with_old_descriptor_preserves_newer_read(self):
        newer = []

        def swap_and_read():
            self.replacement.replace(self.path)
            newer.append(self.shared())

        with self.on_stat() as stats, parses() as names, self.on_open(swap_and_read):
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
        self.assertFalse(open_runs._open(self.directory, peer[0]))
        self.assertIs(self.read(opens=0), first)

    def test_late_stat_failure_preserves_newer_replacement(self):
        self.read()
        newer = []

        def fail_after_replacement(_lookup):
            self.replacement.replace(self.path)
            newer.append(self.shared())
            raise FileNotFoundError(self.path)

        with parses() as names, self.on_stat(fail_after_replacement) as stats:
            self.assertIsNone(self.shared())
        self.assertEqual((len(stats), names), (2, [self.directory.name]))
        self.check_kept(newer[0], self.path.stat())
        self.assertIs(parsed.current(self.path, record._state), newer[0])
        self.assertIs(self.read(opens=0), newer[0])

    def test_confirmed_store_fills_empty_cache_after_concurrent_forget(self):
        self.read()
        self.replacement.replace(self.path)

        def drop():
            parsed.forget(self.path, record._state)
            self.assertIsNone(parsed.kept(self.path, record._state))

        with parses() as names, self.on_open(drop):
            state = self.shared()
        self.assertEqual(names, [self.directory.name])
        self.assertEqual(state, self.new)
        self.check_kept(state, self.path.stat())
        self.assertIs(self.read(opens=0), state)

    def test_imported_hint_matches_without_open_and_cannot_block_replacement(self):
        old_stamp = parsed._stamp(self.path.stat())
        # A matching import arriving during stat avoids opening and preserves the object.
        with parses() as names, self.on_stat(
                lambda lookup: (parsed.keep(self.path, record._state, old_stamp, self.old),
                                lookup())[1]) as stats:
            hit = self.shared()
        self.assertEqual((len(stats), names), (1, []))
        self.assertIs(hit, self.old)
        self.check_kept(self.old, self.path.stat())

        # Once confirmed by a read, a delayed failed stat cannot evict the imported object.
        parsed.forget(self.path, record._state)
        parsed.keep(self.path, record._state, old_stamp, self.old)
        confirmed = []

        def fail_after_confirm(_lookup):
            confirmed.append(self.shared())
            raise FileNotFoundError(self.path)

        with parses() as names, self.on_stat(fail_after_confirm):
            self.assertIsNone(self.shared())
        self.assertEqual(names, [])
        self.assertIs(confirmed[0], self.old)
        self.check_kept(self.old, self.path.stat())

        # A stale hint arriving during the first stat or open cannot block a measured replacement.
        self.replacement.replace(self.path)
        new_info = self.path.stat()
        parsed.forget(self.path, record._state)
        with parses() as names, self.on_stat(
                lambda lookup: (parsed.keep(self.path, record._state, old_stamp, self.old),
                                lookup())[1]):
            during_stat = self.shared()
        self.assertEqual((names, during_stat), ([self.directory.name], self.new))
        self.check_kept(during_stat, new_info)

        parsed.forget(self.path, record._state)
        with parses() as names, self.on_open(
                lambda: parsed.keep(self.path, record._state, old_stamp, self.old)):
            during_open = self.shared()
        self.assertEqual((names, during_open), ([self.directory.name], self.new))
        self.check_kept(during_open, new_info)
        self.assertIs(self.read(opens=0), during_open)

    def test_symlink_switching_back_to_original_target_rejects_stale_reader(self):
        target_a, target_b = self.directory / "a.json", self.directory / "b.json"
        self.path.replace(target_a)
        self.replacement.replace(target_b)
        info_a = target_a.stat()
        self.path.symlink_to(target_a)
        self.check_kept(self.read(), info_a)

        def switch_to(target):
            link = self.directory / "run.link"
            link.symlink_to(target)
            link.replace(self.path)

        switch_to(target_b)
        returned_a = []

        def advance_and_switch_back():
            self.assertEqual(self.shared(), self.new)
            switch_to(target_a)
            # Switching back to an older target must still replace B, and its new entry
            # must reject the paused B reader even though the stamp matches A's earlier one.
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

        # Malformed record leaves no bad value and recovers once replaced.
        bad = self.directory / "bad.tmp"
        bad.write_text("{not-json")
        bad.replace(self.path)
        self.assertIsNone(self.read())
        self.assertIsNone(parsed.current(self.path, record._state))
        self.replacement.replace(self.path)
        self.check_kept(self.read(), self.path.stat())

        # Absent path clears kept and recovers once recreated.
        self.path.unlink()
        self.assertIsNone(self.read(opens=0))
        self.assertIsNone(parsed.kept(self.path, record._state))
        self.path.write_text(json.dumps(self.old))
        info = self.path.stat()

        # Fresh file is not kept until aged past FRESH.
        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", return_value=info.st_ctime_ns):
            fresh = self.read()
            self.assertEqual(fresh, self.old)
            self.assertIsNone(parsed.kept(self.path, record._state))
            self.assertIsNone(parsed.written(self.path, record._state, fresh))
        self.check_kept(self.read(), info)


if __name__ == "__main__":
    unittest.main(verbosity=2)
