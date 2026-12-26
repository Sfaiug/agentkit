"""An uncut suite's quick set fits in its slowest entry's time, not the whole record, and no set
outgrows five minutes.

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
REDS = {"t/a.sh": {"landings": {"r1", "r2", "r3"}}, "t/b.sh": {"landings": {"r1", "r2"}},
        "t/c.sh": {"landings": {"r1"}}}
UNCUT = "sh suite.sh"
CUT = ': "$AK_SHARD"; sh suite.sh'


class UncutQuickSetAllowance(unittest.TestCase):
    def chosen(self, line, piece, times=TIMES):
        with tempfile.TemporaryDirectory(prefix="ak-uncut-") as tmp:
            wt = Path(tmp)
            (wt / "t").mkdir()
            for name in times:
                (wt / name).write_text("true\n")
            lp = SimpleNamespace(wt=wt, state={"repo": "/acme", "worktree": str(wt)},
                                 scratch=False, upstream="origin/main", base_sha="base")
            with (patch.object(gitcall, "declared_suite", return_value=line),
                  patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(times))),
                  patch.object(suite_times, "origins", return_value={}),
                  patch.object(history, "test_audit", return_value=(REDS, piece, 1)),
                  patch.object(gitcall, "git", return_value="tree"),
                  patch.object(deliver, "turn_path", return_value=wt / "turn"),
                  patch.object(land, "red_tests", return_value=[])):
                return round_tests.chosen(lp)

    def test_an_uncut_suite_fits_in_its_slowest_entry(self):
        self.assertEqual(self.chosen(UNCUT, None), (UNCUT, ["t/a.sh", "t/c.sh"]))
        self.assertEqual(self.chosen(UNCUT, 1000), (UNCUT, ["t/a.sh", "t/c.sh"]))
        self.assertEqual(self.chosen(CUT, None), (CUT, ["t/a.sh", "t/c.sh"]))
        decimal = {"t/a.sh": 10.1, "t/b.sh": 40.3, "t/c.sh": 30.2}
        self.assertEqual(self.chosen(UNCUT, None, decimal), (UNCUT, ["t/a.sh", "t/c.sh"]))
        self.assertEqual(self.chosen(CUT, None, decimal), (CUT, ["t/a.sh", "t/c.sh"]))

    def test_a_cut_suite_with_a_landing_piece_keeps_its_piece_allowance(self):
        self.assertEqual(self.chosen(CUT, 1000), (CUT, ["t/a.sh", "t/b.sh", "t/c.sh"]))

    def test_no_quick_set_outgrows_five_minutes_however_long_a_piece_takes(self):
        times = {"t/a.sh": 250, "t/b.sh": 400, "t/c.sh": 60}
        for line, piece in ((CUT, 1800), (CUT, None), (UNCUT, None)):
            with self.subTest(line=line, piece=piece):
                self.assertEqual(self.chosen(line, piece, times), (line, ["t/a.sh"]))


if __name__ == "__main__":
    unittest.main()
