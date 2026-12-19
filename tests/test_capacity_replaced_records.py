"""Refreshing a branch releases only whole receipts proved obsolete by the lookup."""

from itertools import product
import os, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_capacity_select_needed import OverlappingReads
from test_delivery_parsed_selection import EIO, _boom
from agentkit import parsed, record


class ReplacedRecords(OverlappingReads):
    def whole(self): return (kept := parsed.kept(self.path, record._state)) and kept[1]
    def saved_repo(self): return record.saved_repo(self.directory)
    def other_branches(self): return record.branches(self.other)

    def test_six_mib_released_even_when_the_branch_did_not_change(self):
        paths = [self.receipt(n, notes="x" * (2 << 20)) for n in ("same", "other", "gone")]
        self.assertEqual([len(record.read_state(d, shared=True)["notes"]) for d, _ in paths], [2 << 20] * 3)
        self.receipt("same", notes="")
        self.receipt("other", branch="ak/new", notes="")
        paths[-1][1].unlink()
        with self.on_stat() as stats:
            self.assertEqual(self.branches(), {"ak/same", "ak/new"})
        self.assertEqual((sorted(stats), [parsed.kept(p, record._state) for _, p in paths], self.traced(self.branches)),
                         (["other", "same"], [None] * 3, ({"ak/same", "ak/new"}, [])))

    def test_bad_or_fresh_replacement_and_failed_open(self):
        for raw in ("{", "null", b"\xff", None):
            self.write("ak/a")
            self.shared()
            self.write(raw=raw)
            with patch.object(parsed, "FRESH", 10**20):
                self.assertEqual((self.branches(), self.whole(), parsed.kept(self.path, record._named)), (set() if raw else {"ak/b"}, None, None))
        self.shared()
        self.write("ak/c")
        with self.fail_on(Path, "open", self.path):
            self.assertEqual(self.branches(), set())
        self.assertEqual((self.whole(), self.branches()), (None, {"ak/c"}))

    def test_only_a_proven_absence_survives_a_failed_retry(self):
        self.write()
        for error in (EIO, FileNotFoundError(), NotADirectoryError(), IsADirectoryError()):
            whole = self.shared()
            with patch.object(os, "stat", side_effect=[error, EIO]) as stat:
                self.assertIsNone(record._read_named(self.path))
            self.assertEqual((stat.call_count, self.whole() is (whole if error is EIO else None)), (2, True))

    def test_next_compact_hit_releases_a_whole_after_the_census(self):
        self.write("ak/a")
        whole = self.shared()
        self.write()
        with parsed.CENSUS_LOCK:
            self.assertEqual((self.pool.submit(self.branches).result(10), self.whole() is whole), ({"ak/b"}, True))
        with self.on_stat() as stats:
            self.assertEqual(self.traced(self.branches), ({"ak/b"}, []))
        self.assertEqual((stats, self.whole()), (["fix-api"], None))

    def targets(self, *other):
        self.other, self.entries = str(self.root / "other"), {}
        for name in "abc":
            self.write("ak/" + name, **({"repo": self.other} if name in other else {}))
            target = self.path.replace(self.root / name)
            self.entries[name] = parsed._stamp(target.stat()), record._state(target)
        self.point("a")

    def point(self, name, *, forget=False):
        forget and self.forget(self.path)
        self.path.unlink(missing_ok=True)
        self.path.symlink_to(self.root / name)

    def import_whole(self, name):
        parsed.forget(self.path, record._state)
        parsed.keep(self.path, record._state, *self.entries[name])
        return self.entries[name][1]

    def test_descriptor_measurements_survive_an_uncacheable_read(self):
        self.targets()
        a = self.shared()
        self.point("b")
        finish = self.blocked(self.branches)
        self.point("a")
        with patch.object(os, "fstat", side_effect=[self.path.stat(), EIO]):
            self.assertEqual((finish(), self.whole() is a, parsed.kept(self.path, record._named)), ({"ak/a"}, True, None))
        (self.root / "b").write_bytes(b"\xff")
        for rewrite in (False, True):
            self.point("a", forget=True)
            with self.on_stat(self.path, lambda n: not rewrite and self.point("b")):
                finish = self.blocked(self.branches, at=(os, "fstat") if rewrite else (Path, "open"))
            self.import_whole("a")
            rewrite and self.path.write_bytes((self.root / "c").read_bytes() + b" ")
            self.assertEqual((finish(), self.whole(), parsed.kept(self.path, record._named)), ({"ak/c"} if rewrite else set(), None, None))

    def test_stat_a_open_b_then_import_before_or_during_recheck(self):
        self.targets()
        cases = (("a", None, "a", "a"), ("a", None, EIO, None), ("c", None, EIO, "c"), ("c", "a", EIO, None),
                 ("a", "a", EIO, None), ("a", "a", "b", None), ("c", "a", "a", "a"), ("a", "c", EIO, "c"),
                 ("a", "c", "b", None), ("a", "c", "b", "c"), ("a", "a", "b", "a"))
        for name, again, final, kept in cases:
            self.point("a", forget=True)
            with self.on_stat(self.path, lambda n: self.point("b")):
                finish = self.blocked(self.branches, at=(Path, "open") if name == "c" else (record, "_parsed"))
            if final is not EIO or not again:
                self.point(name if final is EIO else final)
            self.import_whole(name)
            def recheck(n):
                self.assertFalse(parsed._LOCK.locked())
                again and n == 1 and (self.import_whole(again), kept and self.point(kept))  # then the path names what stays
                if final is EIO: raise EIO
            with self.on_stat(self.path, recheck) as stats:
                self.assertEqual(finish(), {"ak/b"})
            looks = 1 + (final is not EIO and again not in (None, final))  # a whole changed in a stat: a look more
            self.assertEqual((stats, self.whole() is (self.entries[kept][1] if kept else None)), (["fix-api"] * looks, True))

    def test_churning_hints(self):
        self.targets()
        stat = os.stat
        for fresh, after, last in product((False, True), (False, True), ("b", None, EIO)):
            self.point("a", forget=True)

            def replace(path):
                self.assertFalse(parsed._LOCK.locked())
                n = lookup.call_count
                self.assertLessEqual(n, 3)
                name = ("b", "c", last)[n - 1]
                if name is EIO: raise EIO
                info = stat(path) if after else None
                if name: self.import_whole(name)
                return info or stat(path)

            # A fresh file skips publication, so retirement has to make both rechecks itself.
            with patch.object(parsed, "FRESH", 10**20 if fresh else 0), patch.object(os, "stat", side_effect=replace) as lookup:
                self.assertEqual(record._read_named(self.path), record._named(self.entries["a"][1]))
            self.assertEqual(lookup.call_count, 3)
            kept = "c" if last is EIO else last
            self.assertIs(self.whole(), self.entries[kept][1] if kept else None)
            self.point("c")
            self.assertEqual(record._read_named(self.path)["branch"], "ak/c")
            self.assertIs(self.whole(), self.entries["c"][1] if last is EIO else None)

    def test_late_import_of_the_old_stamp_after_stat_or_disappearance(self):
        self.targets()
        for gone in (False, True):
            self.point("a", forget=True)
            if gone:
                self.assertEqual(self.branches(), {"ak/a"})
                self.path.unlink()
            else:
                self.shared()
                self.point("b")
                with parsed.CENSUS_LOCK:
                    self.assertEqual(self.pool.submit(self.branches).result(10), {"ak/b"})
            stat = os.stat
            def import_old(path):
                if lookup.call_count > 1: raise EIO
                self.import_whole("a")
                return stat(path)
            with patch.object(os, "stat", side_effect=import_old) as lookup:
                got = record._read_named(self.path)
            self.assertEqual((lookup.call_count, got and got["branch"], self.whole()), (2, None if gone else "ak/b", None))

    def test_confirmation_during_the_final_stat(self):
        self.targets("b")
        a = self.shared()
        confirm = lambda: (self.point("a"), self.assertIs(self.shared(), a))
        for during in (False, True):
            self.point("b")
            finish = self.blocked(self.other_branches, at=(record, "_parsed"))
            confirm()
            during and self.point("b")
            with self.on_stat(self.path, lambda n: during and n == 1 and confirm()):
                self.assertEqual((finish(), self.whole() is a), ({"ak/b"}, True))
        lookups = (self.other_branches, {"ak/b"}), (self.saved_repo, self.other)
        for (lookup, expected), mode in product(lookups, ("opened", "imported", "new")):
            self.point("a", forget=True)
            saved = self.shared() if mode == "opened" else self.import_whole("a")
            self.point("b")
            finish = self.blocked(lookup, at=(record, "_parsed"))
            self.point("a")
            mode == "new" and parsed.forget(self.path, record._state)
            latest = self.shared()
            self.assertEqual((self.whole() is latest, (latest is saved) == (mode != "new")), (True, True))
            with self.on_stat(self.path, lambda n: _boom()):
                self.assertEqual((finish(), self.whole() is latest), (expected, True))

    def test_retiring_a_whole_does_not_let_an_older_read_republish(self):
        self.targets("c")
        lookups = (self.other_branches, {"ak/c"}), (self.saved_repo, self.other)
        for (lookup, expected), transient, at in product(lookups, (False, True), ((record, "_parsed"), (os, "stat"))):
            self.point("a", forget=True)
            older = self.blocked(self.shared, at=at)
            self.point("b")
            self.assertEqual(self.shared()["branch"], "ak/b")
            self.point("c")
            with self.on_stat(self.path, lambda n: transient and n == 1 and _boom()):
                self.assertEqual((lookup(), parsed.kept(self.path, record._named)[1]["branch"]), (expected, "ak/c"))
            self.point("a")
            with self.on_stat(self.path, lambda n: n == 1 and (self.point("c"), self.assertEqual(lookup(), expected))):
                self.assertEqual((older()["branch"], self.whole()), ("ak/a", None))

    def test_other_files_retiring_leave_a_read_to_publish(self):
        def retire(name):
            self.assertIsNotNone(record.read_state(self.receipt(name)[0], shared=True))
            self.assertEqual((record._read_named(path := self.receipt(name, notes="")[1])["run_id"], parsed.kept(path, record._state)), (name, None))
        self.write()
        older = self.blocked(self.shared, at=(record, "_parsed"))
        retire("one")
        with self.on_stat(self.path, lambda n: retire("two")):
            self.assertIs(older(), self.whole())

    def test_detached_snapshot_protects_only_confirmed_imports(self):
        self.targets("b")
        self.point("b")
        self.assertEqual(self.other_branches(), {"ak/b"})
        self.point("a")
        for start, (lookup, expected), case in product(
                ("opened", "imported"), ((self.branches, {"ak/a"}), (self.saved_repo, self.repo)),
                ("unconfirmed", "confirmed", "current", "opened")):
            parsed.forget(self.path, record._state)
            self.shared() if start == "opened" else self.import_whole("a")
            finish, kept = self.blocked(lookup), None
            case != "opened" and self.import_whole("b")
            if case != "unconfirmed":
                self.point("b")
                kept = parsed.current(self.path, record._state) if case == "current" else self.shared()
                self.assertEqual((self.whole() is kept, case == "opened" or kept is self.entries["b"][1]), (True, True))
                self.point("a")
            self.assertEqual((finish(), self.whole() is kept), (expected, True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
