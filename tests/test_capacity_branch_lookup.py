"""A branch lookup sees a replacement published during its compact hit."""

from itertools import count, product
import json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from test_capacity_select_needed import OverlappingReads
from test_delivery_parsed_selection import EIO
from agentkit import look, menu, parsed, record


class BranchLookup(OverlappingReads):
    def setUp(self):
        super().setUp()
        self.write("ak/old")

    def saved_repo(self): return record.saved_repo(self.directory)
    def named(self): return record._read_named(self.path)

    def failing_stats(self, n):
        return patch.object(os, "stat", side_effect=[EIO] * n + [self.path.stat()])

    def warm(self, lookup, expected):
        with self.on_stat() as stats, parses() as opened:
            self.assertEqual(lookup(), expected)
        self.assertEqual((stats, opened), (["fix-api"], []))

    def test_publication_even_if_a_failed_read_then_evicts_it(self):
        for peer, evict, late in product((self.shared, self.branches), (False, True), (False, True)):
            with self.subTest(peer=peer.__name__, evict=evict, late=late):
                self.write("ak/old", forget=True)
                self.assertEqual(self.branches(), {"ak/old"})
                older = self.blocked(self.shared, at=(record, "_parsed")) if late else None
                lookup = self.blocked(self.branches)
                self.write("ak/replacement")
                if peer == self.shared:
                    whole = peer()
                    self.assertEqual(whole["branch"], "ak/replacement")
                    self.assertIs(parsed.kept(self.path, record._state)[1], whole)
                else:
                    self.assertEqual(peer(), {"ak/replacement"})
                if evict:
                    with self.fail_on(os, "stat", self.path):
                        self.assertEqual(peer(), None if peer == self.shared else set())
                    self.assertIsNone(parsed.kept(self.path, record._state if peer == self.shared else record._named))
                if older:
                    self.assertEqual(older()["branch"], "ak/old")
                self.assertEqual(lookup(), {"ak/replacement"})
                self.warm(self.branches, {"ak/replacement"})

    def test_compact_published_during_stat_then_superseded(self):
        other = str(self.root / "other")
        self.assertEqual(self.shared()["branch"], "ak/old")
        self.write("ak/middle")
        lookup = self.blocked(self.saved_repo)
        self.assertEqual(self.branches(), {"ak/middle"})
        self.write("ak/replacement", repo=other)
        self.assertEqual(self.shared()["repo"], other)
        with self.fail_on(os, "stat", self.path):
            self.assertIsNone(self.shared())
        self.assertEqual(lookup(), other)

    def test_matching_whole_and_transient_stat(self):
        self.assertEqual(self.branches(), {"ak/old"})
        hint = record.read_state(self.directory)
        parsed.keep(self.path, record._state, parsed._stamp(self.path.stat()), hint)
        self.assertIs(self.named(), hint)
        self.assertTrue(parsed._KEPT[str(self.path), record._state].hint)

        with self.failing_stats(1) as stat, parses() as opened:
            self.assertIs(self.named(), hint)
        self.assertEqual((stat.call_count, opened), (2, []))
        with self.fail_on(os, "stat", self.path):
            self.assertEqual(self.branches(), set())
        self.assertIsNone(parsed.kept(self.path, record._named))
        self.assertIs(self.shared(), hint)
        with self.on_stat(self.path, lambda n: parsed.forget(self.path, record._state)):
            self.assertIs(self.named(), hint)

    def test_return_to_previous_whole_during_stat_or_open(self):
        first = self.path.replace(self.root / "first")
        self.write("ak/second")
        second = self.path.replace(self.root / "second")

        def point(target):
            self.path.unlink(missing_ok=True)
            self.path.symlink_to(target)

        point(second)
        self.assertEqual(self.branches(), {"ak/second"})
        self.warm(self.branches, {"ak/second"})
        point(first)
        whole = self.shared()
        point(second)
        with self.on_stat(self.path, lambda n: n == 1 and (point(first), self.assertIs(self.shared(), whole))):
            self.assertIs(self.named(), whole)

        point(second)
        parsed.forget(self.path, record._named)
        with patch.object(Path, "open", first.open), patch.object(record, "_parsed", side_effect=AssertionError):
            self.assertIs(self.named(), whole)
        self.assertIsNone(parsed.kept(self.path, record._named))

    def test_saved_repo_and_compact_only_failure(self):
        self.assertEqual(self.traced(self.saved_repo), (self.repo, ["fix-api"]))
        for parser in (record._state, record._named):
            self.assertIsNone(parsed.kept(self.path, parser))
        self.assertEqual(self.branches(), {"ak/old"})
        self.warm(self.saved_repo, self.repo)
        with self.fail_on(os, "stat", self.path):
            self.assertIsNone(self.saved_repo())
        self.assertIsNone(parsed.kept(self.path, record._named))
        self.assertEqual(self.branches(), {"ak/old"})
        other = str(self.root / "other")
        with self.on_stat(self.path, lambda n: n == 1 and (self.write("ak/new", repo=other), self.shared())):
            self.assertEqual(self.saved_repo(), other)
        self.warm(self.saved_repo, other)
        self.write("ak/empty", raw="[]")
        self.assertIsNone(self.shared())
        self.warm(self.saved_repo, None)
        self.write("ak/again")
        with look.one_look():
            self.assertEqual(self.saved_repo(), self.repo)
            self.write("ak/later", repo=other)
            self.assertEqual(self.saved_repo(), self.repo)

    def test_interrupt_each_lock_entry_including_cleanup(self):
        lock = parsed._LOCK

        class Interrupt:
            def __enter__(self):
                if next(entries) == at:
                    raise KeyboardInterrupt
                return lock.__enter__()

            def __exit__(self, *exc):
                return lock.__exit__(*exc)

        self.shared()
        self.write("ak/compact")
        for lookup, failures in product((self.branches, self.saved_repo), range(3)):
            for at in count(1):
                self.branches()
                entries = count(1)
                try:
                    with patch.object(parsed, "_LOCK", Interrupt()), self.failing_stats(failures):
                        lookup()
                except KeyboardInterrupt:
                    self.write(f"ak/next-{at}")
                    self.assertEqual(self.branches(), {f"ak/next-{at}"})
                    self.assertFalse(parsed._LISTINGS)
                else:
                    break

    def test_sibling_lookup_during_census_preserves_the_saved_whole(self):
        save = menu._RunRecords.save

        def replace_then_save(census, dirs, went=None):
            self.assertTrue(self.pool.submit(parsed.CENSUS_LOCK.held_by_other).result(10))
            self.write("ak/new", raw=raw)
            self.assertEqual(self.pool.submit(self.branches).result(10), set() if raw else {"ak/new"})
            save(census, dirs, went)

        with patch.object(menu, "_RUN_RECORDS", None), patch.object(menu._RunRecords, "save", replace_then_save):
            for i, raw in enumerate((None, "[]", "{")):
                self.write(f"ak/active-{i}", state="running")
                original = self.shared()
                with look.one_look():
                    self.assertEqual(menu.run_records(), [(self.directory, original)])
                row = menu._RUN_RECORDS.db.execute("SELECT value FROM records WHERE name = 'fix-api'").fetchone()
                self.assertEqual(json.loads(row[0])[1], original)
            menu._RUN_RECORDS.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
