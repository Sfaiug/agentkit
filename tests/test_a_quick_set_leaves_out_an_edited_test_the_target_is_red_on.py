"""A quick set leaves out a test file the change edits that the target is red on now, a file by a
test of it, by a block of it (`#`) or by another spelling of its path (`./`).  `round_tests.chosen` in-process, stubbed as in
tests/test_a_quick_set_takes_the_quickest_of_equally_red_tests_first.py, the change editing both.
"""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import deliver, gitcall, history, land, round_tests, suite_times

TIMES = {"t/a.sh": 30, "t/b.sh": 2}
UNCUT = "sh suite.sh"


class AnEditedTestTheTargetIsRedOn(unittest.TestCase):
    def test_is_left_out(self):
        lp = SimpleNamespace(wt=Path("/acme"), state={"repo": "/acme", "worktree": "/acme-wt"},
                             scratch=False, upstream="origin/main", base_sha="base")
        for red, chosen in ((["t/a.sh"], (UNCUT, ["t/b.sh"])),
                            (["t/a.sh::case"], (UNCUT, ["t/b.sh"])),
                            (["t/a.sh#3"], (UNCUT, ["t/b.sh"])),
                            (["./t/a.sh"], (UNCUT, ["t/b.sh"])),
                            (["./t/a.sh::case[x#y]"], (UNCUT, ["t/b.sh"])),
                            ([], (UNCUT, ["t/a.sh", "t/b.sh"])), (["t/a.sh", "t/b.sh"], None)):
            with (self.subTest(red=red),
                  patch.object(gitcall, "declared_suite", return_value=UNCUT),
                  patch.object(suite_times, "handed", return_value=json.dumps(TIMES)),
                  patch.object(suite_times, "origins", return_value=dict.fromkeys(TIMES)),
                  patch.object(history, "test_audit", return_value=({}, None, 1)),
                  patch.object(gitcall, "git", return_value="tree"),
                  patch.object(deliver, "turn_path", return_value=Path("/acme-wt/turn")),
                  patch.object(land, "red_tests", return_value=red)):
                self.assertEqual(round_tests.chosen(lp), chosen)


if __name__ == "__main__":
    unittest.main()
