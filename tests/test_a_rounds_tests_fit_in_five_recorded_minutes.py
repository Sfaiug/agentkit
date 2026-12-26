"""A round's ranked tests fit in five recorded minutes whether the suite runs whole or in pieces.

In-process against `round_tests.chosen`: the time record, history and target are stubbed, with
real files in a temporary directory for the checkout's tests.
"""

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import deliver, gitcall, history, land, round_tests, suite_times

TIMES = {"t/a.sh": 10, "t/b.sh": 40, "t/c.sh": 30}
REDS = {"t/a.sh": {"r1", "r2", "r3"}, "t/b.sh": {"r1", "r2"}, "t/c.sh": {"r1"}}
UNCUT = "sh suite.sh"
CUT = ': "$AK_SHARD"; sh suite.sh'


class RoundTestBudget(unittest.TestCase):
    def chosen(self, line, times, reds=REDS):
        with tempfile.TemporaryDirectory(prefix="ak-round-") as tmp:
            wt = Path(tmp)
            (wt / "t").mkdir()
            for name in times:
                (wt / name).write_text("true\n")
            lp = SimpleNamespace(wt=wt, state={"repo": "/acme", "worktree": str(wt)},
                                 scratch=False, upstream="origin/main", base_sha="base")
            with (patch.object(gitcall, "declared_suite", return_value=line),
                  patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(times))),
                  patch.object(suite_times, "origins", return_value={}),
                  patch.object(history, "round_audit", return_value=(reds, [])),
                  patch.object(gitcall, "git", return_value="tree"),
                  patch.object(deliver, "turn_path", return_value=wt / "turn"),
                  patch.object(land, "red_tests", return_value=[])):
                return round_tests.chosen(lp)

    def test_a_suite_with_no_failure_history_runs_in_full(self):
        times = {"t/slow.sh": 70, **{f"t/{i}.sh": 50 / 18 for i in range(18)}}
        for line in (UNCUT, CUT):
            with self.subTest(line=line):
                self.assertEqual(self.chosen(line, times, {}), (line, sorted(times)))

    def test_unscored_tests_fill_the_time_left_quickest_first(self):
        times = {"t/a.sh": 290, "t/b.sh": 7, "t/c.sh": 6, "t/d.sh": 4}
        self.assertEqual(self.chosen(CUT, times, {"t/a.sh": {"r1"}}),
                         (CUT, ["t/a.sh", "t/d.sh", "t/c.sh"]))

    def test_five_recorded_minutes_in_every_project(self):
        for line in (UNCUT, CUT):
            with self.subTest(line=line):
                self.assertEqual(self.chosen(line, TIMES), (line, list(TIMES)))
                times = {"t/a.sh": 100.1, "t/b.sh": 100.2, "t/c.sh": 99.7}
                self.assertEqual(self.chosen(line, times), (line, list(times)))
                times["t/c.sh"] = 99.8
                self.assertEqual(self.chosen(line, times), (line, ["t/a.sh", "t/b.sh"]))
                times = {"t/a.sh": 1e-28, "t/b.sh": 300, "t/c.sh": 200}
                self.assertEqual(self.chosen(line, times), (line, ["t/a.sh", "t/c.sh"]))


if __name__ == "__main__":
    unittest.main()
