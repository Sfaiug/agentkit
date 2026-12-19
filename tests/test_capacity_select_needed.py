"""Overlapping record lookups keep a whole receipt only when one of them answers with it."""

from concurrent.futures import ThreadPoolExecutor
from itertools import product
import os, sys, threading, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import parses
from test_delivery_parsed_selection import Selection
from agentkit import parsed, record


class OverlappingReads(Selection):
    def setUp(self):
        super().setUp()
        self.pool = self.enterContext(ThreadPoolExecutor(2))

    def write(self, branch="ak/b", state="running", **fields):
        self.directory, self.path = self.receipt("fix-api", branch=branch, state=state, notes="payload", **fields)

    def branches(self): return record.branches(self.repo)
    def shared(self): return record.read_state(self.directory, shared=True)
    def excluded(self): return list(record.matching(lambda s: False))
    def selected(self): return next((s for _, s in record.matching(self.running)), None)

    def running(self, state):
        self.assertFalse(parsed._LOCK.locked())
        return state["state"] == "running"

    def excluding(self, during):
        """An exclusion of the record that runs `during` once it parsed the whole, before it decides."""
        ran = []
        self.assertEqual(list(record.matching(lambda s: "notes" in s and ran.append(during()))), [])
        return ran[0]

    def blocked(self, peer, *, fail=False, at=(os, "stat")):
        """`peer` on a thread, held after its first call of `at` until the returned call lets it go."""
        real, paused, resume = getattr(*at), threading.Event(), threading.Event()

        def hold(*a, **kw):
            done = real(*a, **kw)
            if threading.current_thread() is not threading.main_thread():
                paused.set()
                self.assertTrue(resume.wait(10))
                if fail:
                    raise PermissionError("no")
            return done
        with patch.object(*at, hold):
            future = self.pool.submit(peer)
            self.assertTrue(paused.wait(10))
        return lambda: (resume.set(), future.result(10))[1]


class SelectNeeded(OverlappingReads):
    def assert_warm(self, whole=None, branch="ak/b"):
        """Later lookups answer from what is kept, opening nothing, and a whole is kept only if chosen."""
        with parses() as opened:
            self.assertEqual((self.branches(), self.excluded()), ({branch}, []))
            if whole is not None:
                self.assertEqual((self.shared() is whole, self.selected() is whole), (True, True))
        kept = parsed.kept(self.path, record._state)
        self.assertEqual((opened, kept and kept[1]), ([], whole))

    def test_overlapping_lookups_keep_a_whole_only_for_one_that_answers_with_it(self):
        peers = self.branches, self.excluded, self.shared, self.selected
        for peer, start, stale in product(peers, ("nested", "threaded", "failing"), (False, True)):
            with self.subTest(peer=peer.__name__, start=start, stale=stale):
                parsed._KEPT.clear()
                if stale:
                    self.write("ak/old")
                    self.assertEqual(self.branches(), {"ak/old"})
                self.write(state="pass" if peer == self.excluded else "running")
                fail = start == "failing"
                answer = self.excluding(peer) if start == "nested" else self.excluding(lambda: self.blocked(peer, fail=fail))()
                if peer in (self.shared, self.selected) and not fail:
                    self.assertEqual(answer["notes"], "payload")
                    self.assert_warm(answer)
                else:
                    self.assertEqual(answer, {self.branches: set() if fail else {"ak/b"}, self.excluded: [],
                                              self.shared: None, self.selected: None}[peer])
                    self.assert_warm()

    def test_older_names_confirmed_or_kept_late_are_rechecked_against_the_file(self):
        for late, race in (("confirmed", None), ("confirmed", self.branches), ("confirmed", self.shared), ("kept", None)):
            with self.subTest(late=late, race=race and race.__name__):
                parsed._KEPT.clear()
                self.write("ak/old")
                if late == "confirmed":
                    self.assertEqual(self.branches(), {"ak/old"})
                older = self.blocked(self.branches, at=(os, "stat") if late == "confirmed" else (record, "_parsed_or_none"))
                self.write()
                raced = []

                def recheck(n):
                    if n == 2 and race:
                        self.write("ak/newer")
                        raced.append(race())
                with self.on_stat(self.path, recheck):
                    self.assertEqual(self.excluding(older), {"ak/old"})
                self.assert_warm(raced[0] if race == self.shared else None, "ak/newer" if race else "ak/b")

    def test_late_shared_whole_does_not_prevent_keeping_current_names(self):
        self.write("ak/old")
        older = self.blocked(self.shared, at=(record, "_parsed"))
        self.write(state="pass")
        whole = self.excluding(older)
        self.assertEqual(whole["branch"], "ak/old")
        self.assertIs(parsed.kept(self.path, record._state)[1], whole)
        parsed.forget(self.path, record._state)
        self.assert_warm()

    def test_an_exclusion_cannot_retire_the_whole_if_the_path_switched_back(self):
        live, gone = self.root / "live", self.root / "gone"
        for name, target in (("ak/b", live), ("ak/gone", gone)):
            self.write(name)
            self.path.replace(target)

        def point(target):
            self.path.unlink(missing_ok=True)
            self.path.symlink_to(target)

        for case in ("fresh", "shared", "recheck"):
            parsed._KEPT.clear()
            point(live)
            whole = self.shared() if case != "shared" else self.assertEqual(self.branches(), {"ak/b"})
            point(gone)
            with patch.object(parsed, "FRESH", 10**9 if case == "fresh" else 0), \
                    patch.object(parsed.time, "time_ns", return_value=gone.stat().st_ctime_ns):
                finish = self.blocked(self.excluded, at=(record, "_parsed"))
                if case == "recheck":
                    # Publish competing names without retiring the whole under test.
                    with parsed.CENSUS_LOCK:
                        self.assertEqual(self.pool.submit(self.branches).result(10), {"ak/gone"})
                point(live)
                if case == "shared":
                    self.shared()
                self.assertEqual(finish(), [])
            if case == "shared":
                parsed.forget(self.path, record._state)
            self.assert_warm(whole)

    def test_a_selection_checks_a_hint_imported_during_parse_or_decision(self):
        for disk, census, at in (("running", "pass", (record, "_parsed")), ("pass", "running", (record, "_parsed")),
                                 ("running", "pass", (self, "running"))):
            parsed._KEPT.clear()
            self.write(state=disk)
            hint = {"state": census}
            finish = self.blocked(self.selected, at=at)
            parsed.keep(self.path, record._state, parsed._stamp(self.path.stat()), hint)
            self.assertIs(finish(), hint if census == "running" else None)
            self.assertIs(self.shared(), hint)

    def test_a_late_selection_respects_newer_names(self):
        self.write()

        def end(state):
            self.write("ak/ended", "pass")
            self.assertIsNone(self.selected())
            return self.running(state)
        self.assertEqual([s["state"] for _, s in record.matching(end)], ["running"])
        self.assert_warm(branch="ak/ended")

    def test_the_caller_decides_once_per_parse_outside_the_lock_and_its_errors_reach_it(self):
        def unlocked(call):
            return lambda *a, **kw: (self.assertFalse(parsed._LOCK.locked()), call(*a, **kw))[1]
        for answer in (False, True):
            parsed._KEPT.clear()
            self.write()
            asked = []

            def want(state):
                self.assertFalse(parsed._LOCK.locked())
                asked.append("notes" in state)
                return answer
            with patch.object(os, "stat", unlocked(os.stat)), patch.object(os, "fstat", unlocked(os.fstat)), \
                    patch.object(Path, "open", unlocked(Path.open)):
                found = [[s for _, s in record.matching(want)] for _ in range(2)]
            self.assertEqual(asked, [True, answer])
            self.assertTrue(found == [[], []] if not answer else found[0][0] is found[1][0])
        class Ambiguous:
            def __bool__(self): raise ValueError("ambiguous")
        throw = lambda error: (_ for _ in ()).throw(error)
        for error, want in ((ValueError, lambda s: Ambiguous()), (OSError, lambda s: throw(OSError())),
                            (RecursionError, lambda s: throw(RecursionError())), (KeyError, lambda s: s["absent"])):
            for names in (False, True):
                parsed._KEPT.clear()
                names and self.branches()
                with self.assertRaises(error):
                    list(record.matching(want))
                self.assertIsNone(parsed.kept(self.path, record._state))


if __name__ == "__main__":
    unittest.main(verbosity=2)
