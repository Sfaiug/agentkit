"""A test file the record times whole ranks by the distinct runs its failures stopped within WINDOW:
two of its tests stopping different runs count each run, two failing in the same run count it once.
Everything else stays as it is: which name a failure counts for (its own, else its file's before
`::`, as the record times it), what is held, and how names are spelled.

In-process against `history.round_audit` and `round_tests.chosen` on a sandbox HOME with real
`history.db` rows and injected clock (`AK_ROUND_CLOCK`).
"""

import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import deliver, gitcall, history, land, round_tests, suite_times

LINE = "sh suite.sh"
NOW = 1_900_000_000
DAY = 86400


class TestFileDistinctLandingRanking(Sandbox):
    def setUp(self):
        super().setUp()
        self._seq = 0
        self.clock = self.root / "round-clock"
        self.clock.write_text(str(NOW))
        self.enterContext(patch.dict(os.environ, {"AK_ROUND_CLOCK": str(self.clock)}))

    def _record(self, repo, tests, *, run_id=None, kind="landing", flaky=(), at=NOW - DAY,
                task_files=None, round_no=1):
        if run_id is None:
            self._seq += 1
            run_id = f"20261210-2100-run-{self._seq}"
        history.start_run(run_id, repo=repo, started_at=at, task_files=task_files)
        with patch.object(history.time, "time", return_value=at):
            history.test_reds((Path("/runs") / run_id, round_no, kind, "tree"),
                              {"suite": list(tests)}, list(flaky))
        return run_id

    def _handed(self, repo, record):
        wt = self.root / f"wt-{repo}-{self._seq}"
        wt.mkdir(parents=True, exist_ok=True)
        for name in record:
            file = name.partition("::")[0]
            (wt / file).parent.mkdir(parents=True, exist_ok=True)
            (wt / file).write_text("true\n")
        lp = SimpleNamespace(wt=wt, scratch=False, upstream="origin/main", base_sha="base",
                             state={"repo": f"/{repo}", "worktree": str(wt)})
        with (patch.object(gitcall, "declared_suite", return_value=LINE),
              patch.object(suite_times, "snapshot", return_value=(repo, json.dumps(record))),
              patch.object(suite_times, "origins", return_value={}),
              patch.object(gitcall, "git", return_value="tree"),
              patch.object(deliver, "turn_path", return_value=wt / "turn"),
              patch.object(land, "red_tests", return_value=[])):
            got = round_tests.chosen(lp)
        return got[1] if got else []

    def test_tests_stopping_different_runs_sum_while_same_run_counts_once(self):
        # Two tests of t/f.py each stopped two distinct runs: 4 > 3 for t/g.py.
        for tests in (["t/f.py::test_a"], ["t/f.py::test_a"],
                      ["t/f.py::test_b"], ["t/f.py::test_b"],
                      ["t/g.py::test_c"], ["t/g.py::test_c"], ["t/g.py::test_c"]):
            self._record("acme", tests)
        self.assertEqual(self._handed("acme", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/f.py", "t/g.py"])

        # Two tests of t/h.py failed together in the same two runs: 2 < 3 for t/k.py.
        for tests in (["t/h.py::test_d", "t/h.py::test_e"],
                      ["t/h.py::test_d", "t/h.py::test_e"],
                      ["t/k.py::test_f"], ["t/k.py::test_f"], ["t/k.py::test_f"]):
            self._record("beta", tests)
        self.assertEqual(self._handed("beta", {"t/h.py": 10.0, "t/k.py": 10.0}), ["t/k.py", "t/h.py"])

    def test_partial_overlap_and_whole_file_failures_union_distinct_runs(self):
        # t/f.py: test_a in {r1, r2}, test_b in {r2, r3}, whole file in {r1, r4} -> 4 distinct runs.
        r1 = self._record("overlap", ["t/f.py::test_a", "t/f.py"])
        r2 = self._record("overlap", ["t/f.py::test_a", "t/f.py::test_b"])
        r3 = self._record("overlap", ["t/f.py::test_b"])
        r4 = self._record("overlap", ["t/f.py"])
        for _ in range(3):
            self._record("overlap", ["t/g.py::test_c"])
        reds, _ = history.round_audit("overlap", NOW - round_tests.WINDOW)
        self.assertEqual(reds["t/f.py::test_a"], {r1, r2})
        self.assertEqual(reds["t/f.py::test_b"], {r2, r3})
        self.assertEqual(reds["t/f.py"], {r1, r4})
        self.assertEqual(self._handed("overlap", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/f.py", "t/g.py"])

    def test_window_flaky_and_non_landing_rows_are_excluded(self):
        # Old rows before WINDOW, flaky rows, and non-landing rows must not add to t/f.py's count.
        old = NOW - round_tests.WINDOW - 1
        edge = NOW - round_tests.WINDOW
        self._record("filt", ["t/f.py::test_a"], at=old)
        self._record("filt", ["t/f.py::test_b"], at=old)
        self._record("filt", [], flaky=["t/f.py::test_a", "t/f.py::test_b"])
        for kind in ("done-when", "chosen", "rules", "tip"):
            self._record("filt", ["t/f.py::test_a"], kind=kind)
        # One run has test_a before WINDOW and test_b at the WINDOW edge: counts once.
        shared = self._record("filt", ["t/f.py::test_a"], at=old)
        self._record("filt", ["t/f.py::test_b"], run_id=shared, at=edge)
        for _ in range(2):
            self._record("filt", ["t/g.py::test_c"])
        reds, _ = history.round_audit("filt", edge)
        self.assertNotIn("t/f.py::test_a", reds)
        self.assertEqual(reds["t/f.py::test_b"], {shared})
        self.assertEqual(self._handed("filt", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/g.py", "t/f.py"])

    def test_timed_subtest_counts_for_itself_and_unmatched_spellings_stay_uncounted(self):
        # t/f.py::test_a is timed by its own name, so its 3 stops count for t/f.py::test_a alone,
        # not t/f.py; t/f.py::test_b stops 1 run for t/f.py, behind t/g.py's 2 stops.
        for _ in range(3):
            self._record("own", ["t/f.py::test_a"])
        self._record("own", ["t/f.py::test_b"])
        for _ in range(2):
            self._record("own", ["t/g.py::test_c"])
        times = {"t/f.py::test_a": 1, "t/f.py": 150, "t/g.py": 150}
        self.assertEqual(self._handed("own", times), ["t/f.py::test_a", "t/g.py"])

        # Unmatched spellings (# blocks, ./ prefix mismatch) do not count toward the file.
        for _ in range(3):
            self._record("spell", ["t/f.sh#1"])
            self._record("spell", ["./t/f.sh::test_a"])
        self._record("spell", ["t/g.sh::test_b"])
        self.assertEqual(self._handed("spell", {"t/f.sh": 10.0, "t/g.sh": 10.0}), ["t/g.sh", "t/f.sh"])

    def test_a_large_file_list_stays_out_of_the_sorted_rows(self):
        files = [f"src/file{i:04}.py" for i in range(1400)]
        tests = ["t/a.py::test_case[" + "x" * 8192 + "]", "t/b.py::test_other"]
        run = self._record("large", tests, task_files=json.dumps(files))
        db = history._connect(readonly=True)
        # Scale the row limit down so each original record fits, but their concatenation fails.
        limit = 32768
        self.assertGreater(len(json.dumps(files)) + len(tests[0]), limit)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limit)
        with patch.object(history, "_connect", return_value=db):
            audit = history.round_audit("large", NOW - round_tests.WINDOW)
        self.assertTrue(audit.complete)
        stops, past = audit
        self.assertEqual(stops, {test: {run} for test in tests})
        self.assertCountEqual(past, [(run, test, frozenset(files), 2) for test in tests])

    def test_one_file_set_per_run(self):
        since = NOW - round_tests.WINDOW
        r1 = self._record("dedup", ["t/a.py::one", "t/a.py::two", "t/b.py::three"],
                          task_files='["src/a.py", "src/shared.py"]')
        self._record("dedup", ["t/a.py::one"], run_id=r1, kind="chosen", at=NOW - DAY + 1, round_no=2)
        self._record("dedup", ["t/a.py::two", "t/b.py::three"], run_id=r1, at=NOW - DAY + 2, round_no=3)
        r2 = self._record("dedup", ["t/a.py::one", "t/c.py::four"], task_files='["src/b.py"]')
        r_old = self._record("dedup", ["t/old.py::x", "t/old.py::y"],
                             at=since - 1, task_files='["src/old.py"]')
        r_empty = self._record("dedup", ["t/e.py::one", "t/e.py::two"], task_files="[]")
        r_none = self._record("dedup", ["t/n.py::one", "t/n.py::two"], task_files=None)
        r_blank = self._record("dedup", ["t/k.py::one", "t/k.py::two"], task_files="")
        r_bad = self._record("dedup", ["t/m.py::one", "t/m.py::two"], task_files="{broken")
        r_nonlist = self._record("dedup", ["t/o.py::one", "t/o.py::two"],
                                 task_files='{"src/a.py": 1}')
        r_mixed = self._record("dedup", ["t/p.py::one", "t/p.py::two"],
                               task_files='["src/a.py", 1]')
        r_curr = self._record("dedup", ["t/curr.py::one"], task_files='["src/curr.py"]')

        expected_stops = {
            "t/a.py::one": {r1, r2}, "t/a.py::two": {r1}, "t/b.py::three": {r1},
            "t/c.py::four": {r2}, "t/e.py::one": {r_empty}, "t/e.py::two": {r_empty},
            "t/n.py::one": {r_none}, "t/n.py::two": {r_none},
            "t/k.py::one": {r_blank}, "t/k.py::two": {r_blank},
            "t/m.py::one": {r_bad}, "t/m.py::two": {r_bad},
            "t/o.py::one": {r_nonlist}, "t/o.py::two": {r_nonlist},
            "t/p.py::one": {r_mixed}, "t/p.py::two": {r_mixed},
        }
        expected_past = {
            (r1, "t/a.py::one"): (frozenset({"src/a.py", "src/shared.py"}), 1),
            (r1, "t/a.py::two"): (frozenset({"src/a.py", "src/shared.py"}), 2),
            (r1, "t/b.py::three"): (frozenset({"src/a.py", "src/shared.py"}), 2),
            (r2, "t/a.py::one"): (frozenset({"src/b.py"}), 2),
            (r2, "t/c.py::four"): (frozenset({"src/b.py"}), 2),
            (r_old, "t/old.py::x"): (frozenset({"src/old.py"}), 2),
            (r_old, "t/old.py::y"): (frozenset({"src/old.py"}), 2),
            (r_empty, "t/e.py::one"): (frozenset(), 2),
            (r_empty, "t/e.py::two"): (frozenset(), 2),
        }

        def check_audit(interleave=False):
            real_connect = history._connect

            def connect(**kw):
                db = real_connect(**kw)
                # Separate rows of each run to verify decoding does not depend on query ordering.
                return SimpleNamespace(
                    execute=lambda sql, params: sorted(
                        db.execute(sql, params).fetchall(), key=lambda row: (row[1], row[0])),
                    close=db.close,
                )

            with patch.object(history.json, "loads", wraps=json.loads) as loads:
                if interleave:
                    with patch.object(history, "_connect", side_effect=connect):
                        stops, past = history.round_audit("dedup", since, current=r_curr)
                else:
                    stops, past = history.round_audit("dedup", since, current=r_curr)
            self.assertEqual(stops, expected_stops)
            self.assertEqual(len(past), len(expected_past))
            self.assertEqual({(run, test): (paths, named) for run, test, paths, named in past},
                             expected_past)
            self.assertEqual(loads.call_count, 7)
            by_run = {}
            for run, _, paths, _ in past:
                self.assertIsInstance(paths, frozenset)
                by_run.setdefault(run, []).append(paths)
            for sets in by_run.values():
                self.assertEqual(len({id(s) for s in sets}), 1)
            self.assertIsNot(by_run[r1][0], by_run[r2][0])
            self.assertIsNot(by_run[r1][0], by_run[r_old][0])
            return by_run

        first = check_audit(interleave=False)
        check_audit(interleave=True)
        with self.assertRaises(AttributeError):
            first[r1][0].add("src/mutated.py")

        # Subsequent calls see updated task_files because the cache stays local to each read.
        history.update_run(r1, task_files='["src/updated.py"]')
        _, updated = history.round_audit("dedup", since, current=r_curr)
        r1_updated = [paths for run, _, paths, _ in updated if run == r1]
        self.assertEqual(len(r1_updated), 3)
        self.assertEqual(r1_updated[0], frozenset({"src/updated.py"}))
        self.assertEqual(len({id(s) for s in r1_updated}), 1)
        self.assertIsNot(r1_updated[0], first[r1][0])


if __name__ == "__main__":
    unittest.main()
