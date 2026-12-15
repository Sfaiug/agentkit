"""A test file the record times whole ranks by the distinct runs its failures stopped within WINDOW:
two of its tests stopping different runs count each run, two failing in the same run count it once.
Everything else stays as it is: which name a failure counts for (its own, else its file's before
`::`, as the record times it), what is held, and how names are spelled.

In-process against `history.test_audit` and `round_tests.chosen` on a sandbox HOME with real
`history.db` rows and injected clock (`AK_ROUND_CLOCK`).
"""

import json
import os
from pathlib import Path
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

    def _record(self, repo, tests, *, run_id=None, kind="landing", flaky=(), at=NOW - DAY):
        if run_id is None:
            self._seq += 1
            run_id = f"20261210-2100-run-{self._seq}"
        history.start_run(run_id, repo=repo, started_at=at)
        with patch.object(history.time, "time", return_value=at):
            history.test_reds((Path("/runs") / run_id, 1, kind, "tree"),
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
        self.assertEqual(self._handed("acme", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/f.py"])

        # Two tests of t/h.py failed together in the same two runs: 2 < 3 for t/k.py.
        for tests in (["t/h.py::test_d", "t/h.py::test_e"],
                      ["t/h.py::test_d", "t/h.py::test_e"],
                      ["t/k.py::test_f"], ["t/k.py::test_f"], ["t/k.py::test_f"]):
            self._record("beta", tests)
        self.assertEqual(self._handed("beta", {"t/h.py": 10.0, "t/k.py": 10.0}), ["t/k.py"])

    def test_partial_overlap_and_whole_file_failures_union_distinct_runs(self):
        # t/f.py: test_a in {r1, r2}, test_b in {r2, r3}, whole file in {r1, r4} -> 4 distinct runs.
        r1 = self._record("overlap", ["t/f.py::test_a", "t/f.py"])
        r2 = self._record("overlap", ["t/f.py::test_a", "t/f.py::test_b"])
        r3 = self._record("overlap", ["t/f.py::test_b"])
        r4 = self._record("overlap", ["t/f.py"])
        for _ in range(3):
            self._record("overlap", ["t/g.py::test_c"])
        reds, _, _ = history.test_audit("overlap", NOW - round_tests.WINDOW)
        self.assertEqual(reds["t/f.py::test_a"]["landings"], {r1, r2})
        self.assertEqual(reds["t/f.py::test_b"]["landings"], {r2, r3})
        self.assertEqual(reds["t/f.py"]["landings"], {r1, r4})
        self.assertEqual(self._handed("overlap", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/f.py"])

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
        reds, _, _ = history.test_audit("filt", edge)
        self.assertEqual(reds["t/f.py::test_a"]["landings"], set())
        self.assertEqual(reds["t/f.py::test_b"]["landings"], {shared})
        self.assertEqual(self._handed("filt", {"t/f.py": 10.0, "t/g.py": 10.0}), ["t/g.py"])

    def test_timed_subtest_counts_for_itself_and_unmatched_spellings_stay_uncounted(self):
        # t/f.py::test_a is timed by its own name, so its 3 stops count for t/f.py::test_a alone,
        # not t/f.py; t/f.py::test_b stops 1 run for t/f.py, behind t/g.py's 2 stops.
        for _ in range(3):
            self._record("own", ["t/f.py::test_a"])
        self._record("own", ["t/f.py::test_b"])
        for _ in range(2):
            self._record("own", ["t/g.py::test_c"])
        # Budget is max(times) = 10.0: t/f.py::test_a (3 stops, 1s) fits, leaving 9s; t/g.py
        # (2 stops, 8s) outranks t/f.py (1 stop, 8s) and takes the remaining room.
        self.assertEqual(
            self._handed("own", {"t/f.py::test_a": 1.0, "t/f.py": 8.0, "t/g.py": 8.0,
                                 "t/pad.py": 10.0}),
            ["t/f.py::test_a", "t/g.py"])

        # Unmatched spellings (# blocks, ./ prefix mismatch) do not count toward the file.
        for _ in range(3):
            self._record("spell", ["t/f.sh#1"])
            self._record("spell", ["./t/f.sh::test_a"])
        self._record("spell", ["t/g.sh::test_b"])
        self.assertEqual(self._handed("spell", {"t/f.sh": 10.0, "t/g.sh": 10.0}), ["t/g.sh"])


if __name__ == "__main__":
    unittest.main()
