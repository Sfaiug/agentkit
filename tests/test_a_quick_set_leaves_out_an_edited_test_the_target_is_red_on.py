"""A quick set leaves out a test file the change edits that the target is red on now, as it does
a red of landings: a file by a test of it (`::`), by a smoke block of it (`#`) or by another
spelling of its path (`./`), and no file but that one.  A file whose own name holds a `#` is
itself, what follows `::` is no path, and a `..` stays, as a symlink may stand before it.
`round_tests.chosen` in-process, stubbed as in
tests/test_a_quick_set_takes_the_quickest_of_equally_red_tests_first.py: the change edits each
file the record times, or landings were red on each test it times, all fitting one piece.
"""

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import deliver, gitcall, history, land, round_tests, suite_times

CUT = ': "$AK_SHARD"; sh suite.sh'


class ATestTheTargetIsRedOn(unittest.TestCase):
    def chosen(self, red, names, edited):
        """What the round runs with the target red on `red`, in a checkout holding the file of
        each of `names`, which the record times: the change editing each file, or, not `edited`,
        landings red on each name."""
        with tempfile.TemporaryDirectory(prefix="ak-held-") as tmp:
            wt = Path(tmp)
            files = {name.partition("::")[0] for name in names}
            for file in files:
                (wt / file).parent.mkdir(exist_ok=True)
                (wt / file).write_text("true\n")
            lp = SimpleNamespace(wt=wt, state={"repo": "/acme", "worktree": str(wt)},
                                 scratch=False, upstream="origin/main", base_sha="base")
            times = json.dumps(dict.fromkeys(names, 1))
            changed = dict.fromkeys(files if edited else ())
            reds = {} if edited else dict.fromkeys(names, {"landings": 1})
            with (patch.object(gitcall, "declared_suite", return_value=CUT),
                  patch.object(suite_times, "handed", return_value=times),
                  patch.object(suite_times, "origins", return_value=changed),
                  patch.object(history, "test_audit", return_value=(reds, len(names), 1)),
                  patch.object(gitcall, "git", return_value="tree"),
                  patch.object(deliver, "turn_path", return_value=wt / "turn"),
                  patch.object(land, "red_tests", return_value=red)):
                return round_tests.chosen(lp)

    def test_holds_its_file_and_no_other(self):
        names = ("t/a.sh", "t/a.sh#b.sh", "t/b.sh")
        for red, held in (([], []),
                          (["t/a.sh"], ["t/a.sh"]),
                          (["t/a.sh::case"], ["t/a.sh"]),
                          (["t/a.sh#3"], ["t/a.sh"]),
                          (["./t/a.sh"], ["t/a.sh"]),
                          (["./t/a.sh::case[x#y]"], ["t/a.sh"]),
                          # a file's own name holds a `#`: no block of t/a.sh
                          (["t/a.sh#b.sh"], ["t/a.sh#b.sh"]),
                          (["t/a.sh#b.sh::case"], ["t/a.sh#b.sh"]),
                          (["./t/a.sh#b.sh#3"], ["t/a.sh#b.sh"]),
                          # were t/x a symlink, another file than t/a.sh
                          (["t/x/../a.sh"], []),
                          # a part named like a path is no path to t/a.sh
                          (["t/b.sh::x/../a.sh"], ["t/b.sh"]),
                          (list(names), list(names))):
            left = sorted(set(names) - set(held))
            for edited in (True, False):
                with self.subTest(red=red, edited=edited):
                    self.assertEqual(self.chosen(red, names, edited), (CUT, left) if left else None)

    def test_holds_a_part_the_record_times_by_that_part_alone(self):
        # Read as paths, both parts would be t/z]: the other file's runs, however ./ spells the red.
        names = ("t/a.sh::case[x/../z]", "t/b.sh::case[y/../z]")
        self.assertEqual(self.chosen(["./t/a.sh::case[x/../z]"], names, edited=False),
                         (CUT, ["t/b.sh::case[y/../z]"]))


if __name__ == "__main__":
    unittest.main()
