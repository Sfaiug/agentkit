"""Among tests that stopped as many landings, the quick set takes the quickest first.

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

TIMES = {"t/a.sh": 30, "t/b.sh": 2}
UNCUT = "sh suite.sh"


class QuickSetTieBreak(unittest.TestCase):
    def chosen(self, reds, times=TIMES):
        with tempfile.TemporaryDirectory(prefix="ak-tie-") as tmp:
            wt = Path(tmp)
            (wt / "t").mkdir()
            for name in times:
                (wt / name).write_text("true\n")
            lp = SimpleNamespace(wt=wt, state={"repo": "/acme", "worktree": str(wt)},
                                 scratch=False, upstream="origin/main", base_sha="base")
            with (patch.object(gitcall, "declared_suite", return_value=UNCUT),
                  patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(times))),
                  patch.object(suite_times, "origins", return_value={}),
                  patch.object(history, "test_audit", return_value=(reds, None, 1)),
                  patch.object(gitcall, "git", return_value="tree"),
                  patch.object(deliver, "turn_path", return_value=wt / "turn"),
                  patch.object(land, "red_tests", return_value=[])):
                return round_tests.chosen(lp)

    def test_equally_red_tests_are_taken_quickest_first(self):
        reds = {"t/a.sh": {"landings": {"r1"}}, "t/b.sh": {"landings": {"r1"}}}
        self.assertEqual(self.chosen(reds), (UNCUT, ["t/b.sh"]))

    def test_more_red_landings_still_comes_before_quicker(self):
        # A quick whole-repository check gets no place of its own ahead of a test that stopped more
        # landings: the owner chose this on 4 Dec 2026 ("Keep as built") over each project's runner
        # naming its quick checks to ak, as every red the record timed then fit but one long one.
        reds = {"t/a.sh": {"landings": {"r1", "r2"}}, "t/b.sh": {"landings": {"r1"}}}
        self.assertEqual(self.chosen(reds), (UNCUT, ["t/a.sh"]))

    def test_equal_landings_and_time_break_by_name(self):
        times = {"t/b.sh": 10, "t/a.sh": 10}
        reds = {"t/b.sh": {"landings": {"r1"}}, "t/a.sh": {"landings": {"r1"}}}
        self.assertEqual(self.chosen(reds, times), (UNCUT, ["t/a.sh"]))


if __name__ == "__main__":
    unittest.main()
