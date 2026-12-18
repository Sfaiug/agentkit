"""A delayed lookup cannot evict a run record another reader just confirmed."""

from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_capacity_overlapping_records import RecordReads
from agentkit import parsed, record


class ConfirmedReads(RecordReads):
    def setUp(self):
        super().setUp()
        self.a = self.path.replace(self.directory / "a.json")
        self.stamp = parsed._stamp(self.a.stat())

    def point_at(self, target):
        self.path.unlink(missing_ok=True)
        self.path.symlink_to(target)

    def current(self):
        return parsed.current(self.path, record._state)

    def prepare(self, cache):
        self.forget()
        self.point_at(self.a)
        if cache == "import":
            self.keep(self.stamp, self.old)
        return self.old if cache in ("cold", "import") else self.shared()

    def reload_a(self):
        self.reloaded = self.prepare("warm")
        self.assertEqual(self.reloaded, self.old)
        self.point_at(self.replacement)

    def check_cached(self, value, lost=None):
        if value is None:
            return self.assertIsNone(parsed.kept(self.path, record._state))
        self.check_kept(value, self.path.stat())
        self.assertIsNone(parsed.written(self.path, record._state, lost))
        self.assertIs(self.read(opens=0), value)

    def interrupt(self, owner, name, *steps, before=False):
        original, actions = getattr(owner, name), iter(steps)

        def run(*args, **kwargs):
            if (step := next(actions, None)) is None:
                return original(*args, **kwargs)
            result = None if before else original(*args, **kwargs)
            step()
            return original(*args, **kwargs) if before else result

        return patch.object(owner, name, autospec=True, side_effect=run)

    def test_only_a_matching_hit_protects_against_a_delayed_failure(self):
        def opened():
            self.point_at(self.replacement)
            with self.interrupt(Path, "open", lambda: self.point_at(self.a), before=True):
                return self.shared()

        def fail(_lookup):
            if hit is None:
                self.point_at(self.replacement)
                self.assertIsNone(self.current())
                self.check_kept(value, self.a.stat())
            else:
                self.assertIs(hit(), value)
            raise error(self.path)

        for cache, hit, error in product(("warm", "import"), (self.shared, self.current, opened, None),
                                         (PermissionError, FileNotFoundError)):
            with self.subTest(cache=cache, hit=hit, error=error):
                value = self.prepare(cache)
                entry = parsed._KEPT[os.fspath(self.path), record._state]
                with self.on_stat(fail):
                    self.assertIsNone(self.read(opens=int(hit is opened), stats=2))
                self.check_cached(value if hit else None)
                if hit:
                    self.assertIs(parsed._KEPT[os.fspath(self.path), record._state], entry)
                    self.point_at(self.replacement)
                    self.check_cached(self.read(opens=1, stats=1), value)

    def test_hit_either_side_of_open_keeps_the_target_still_named(self):
        def confirm():
            self.point_at(self.a)
            if cache == "reimport":
                self.forget()
            if cache in ("cold", "reimport"):
                self.keep(self.stamp, value)
            self.assertIs(hit(), value)
            if before:
                self.point_at(self.replacement)

        for cache, hit, before in product(("cold", "warm", "import", "reimport"),
                                          (self.shared, self.current), (False, True)):
            with self.subTest(cache=cache, hit=hit, before=before):
                value = self.prepare(cache)
                self.point_at(self.replacement)
                with self.interrupt(Path, "open", confirm, before=before):
                    result = self.read(stats=3)
                self.assertEqual(result, self.new)
                self.check_cached(*((result, value) if before else (value, result)))

        # A fresh replacement under a racing hit still avoids caching and re-statting.
        cache, hit, before = "warm", self.current, True
        value = self.prepare(cache)
        self.point_at(self.replacement)
        with patch.object(parsed, "FRESH", 10**9), \
                patch.object(parsed.time, "time_ns", return_value=self.replacement.stat().st_ctime_ns), \
                self.interrupt(Path, "open", confirm, before=True):
            result = self.read(stats=2)
        self.assertEqual(result, self.new)
        self.point_at(self.a)
        self.check_cached(value, result)

    def test_recheck_shares_a_matching_publication_and_preserves_uncertainty(self):
        def hit(action=None):
            if action == "error":
                raise PermissionError
            if action == "forget":
                return self.forget()
            if action == "publish":
                self.published = self.shared()
                return
            if action == "reimport":
                self.prepare("import")
            self.point_at(self.a)
            self.assertIs(self.current(), self.old)
            self.point_at(self.replacement)

        for case in ("error", "hit", "reimport", "forget", "publish"):
            with self.subTest(case=case):
                self.prepare("import")
                self.point_at(self.replacement)
                with self.on_open(hit), self.interrupt(os, "stat", None, None, lambda: hit(case)):
                    result = self.shared()
                self.assertEqual(result, self.new)
                if case == "publish":
                    self.assertIs(result, self.published)
                elif case != "forget":
                    self.point_at(self.a)
                self.check_cached(result if case == "publish" else None if case == "forget" else self.old)

    def test_publication_during_initial_stat_survives(self):
        self.point_at(self.replacement)
        with self.interrupt(os, "stat", self.reload_a), self.interrupt(
                Path, "open", None, lambda: self.point_at(self.a)):
            self.assertEqual(self.shared(), self.new)
        self.check_cached(self.reloaded)

    def test_delayed_hit_on_a_before_or_after_opening_b_keeps_b(self):
        gate = threading.Barrier(2, timeout=10)

        def pause():
            gate.wait()
            gate.wait()

        def deliver():
            gate.wait()
            self.assertIs(reader.result(timeout=10), self.reloaded if reload else value)

        for cache, hit, before in product(("warm", "import", "reload"),
                                          (self.shared, self.current), (False, True)):
            with self.subTest(cache=cache, hit=hit, before=before):
                value = self.prepare(cache)
                reload = cache == "reload"
                with ThreadPoolExecutor(1) as pool, self.interrupt(
                        os, "stat", pause, self.reload_a if reload else None):
                    reader = pool.submit(hit)
                    gate.wait()
                    self.point_at(self.replacement)
                    with self.interrupt(Path, "open", *((None, deliver) if reload else (deliver,)), before=before):
                        result = self.read(opens=2 if reload else 1, stats=3 if reload else 2)
                self.assertEqual(result, self.new)
                self.check_cached(result, value)

    def test_hit_uses_the_matching_entry_even_across_eviction(self):
        for hit, replace in product((self.shared, self.current), (False, True)):
            with self.subTest(hit=hit, replace=replace):
                self.point_at(self.replacement if replace else self.a)
                value = self.shared()
                self.point_at(self.a)
                with self.interrupt(os, "stat", lambda: self.prepare("import" if replace else "cold")):
                    self.assertIs(hit(), self.old if replace else value)
                self.check_cached(self.old if replace else None)

    def test_path_only_reads_keep_existing_eviction_and_refresh_behavior(self):
        read = lambda: parsed.read(self.path, record._state)
        self.point_at(self.a)
        self.assertEqual(read(), self.old)
        with self.interrupt(os, "stat", lambda: (self.point_at(self.replacement), self.forget(), read())):
            self.assertEqual(read(), self.new)
        with self.on_stat(self.fail_after(lambda: self.assertEqual(read(), self.new))), \
                self.assertRaises(FileNotFoundError):
            read()
        self.check_cached(None)
        self.prepare("import")
        with self.on_stat(self.fail_after(lambda: self.assertIs(self.shared(), self.old))), \
                self.assertRaises(FileNotFoundError):
            read()
        self.check_cached(self.old)
        self.prepare("import")
        self.point_at(self.replacement)
        with self.interrupt(Path, "open", lambda: (
                self.point_at(self.a), self.assertIs(self.current(), self.old),
                self.point_at(self.replacement)), before=True):
            self.check_cached(read(), self.old)


if __name__ == "__main__":
    unittest.main(verbosity=2)
