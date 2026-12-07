"""A quick set leaves out a test file the change edits that the target is red on now, as it does
a red of landings: a file by a test of it (`::`) or by a smoke block of it (`#`), a part by all of
its file, and no other.  A name is the file it leads to in the checkout, however spelled: with
`./`, through a directory's `..`, through a link.  A `#` is a file's own where the target's tree
holds a file so named, whatever the change adds or removes, and what follows `::` is no path.
`round_tests.chosen` in-process, stubbed as in
tests/test_a_quick_set_takes_the_quickest_of_equally_red_tests_first.py, in a checkout of real
files: the change edits files the record times, or landings were red on each test it times, all
fitting one piece.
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
# The files of the target's tree, t/also.sh a link to t/a.sh: the change removes the one named
# with a `#`, and adds t/a.sh#3.
TARGET = {"t/a.sh", "t/b.sh", "t/also.sh", "other/a.sh", "t/a.sh#b.sh"}
CHECKOUT = TARGET - {"t/also.sh", "t/a.sh#b.sh"} | {"t/a.sh#3"}


def git(_wt, *args, **_kw):
    """The files of the target's tree to `ls-tree`, and that tree's name to all else."""
    return "\0".join(TARGET) if args[0] == "ls-tree" else "tree"


class ATestTheTargetIsRedOn(unittest.TestCase):
    def chosen(self, red, names, changed=None):
        """What the round runs with the target red on `red`, of the tests the record times by
        `names`.  The change edits the paths `changed`, or, with none, landings were red on each
        name."""
        with tempfile.TemporaryDirectory(prefix="ak-held-") as tmp:
            wt = Path(tmp)
            for directory in ("t/sub", "other/sub"):
                (wt / directory).mkdir(parents=True)
            (wt / "t/link").symlink_to("../other/sub")
            (wt / "t/also.sh").symlink_to("a.sh")
            for file in CHECKOUT:
                (wt / file).write_text("true\n")
            lp = SimpleNamespace(wt=wt, state={"repo": "/acme", "worktree": str(wt)},
                                 scratch=False, upstream="origin/main", base_sha="base")
            times = json.dumps(dict.fromkeys(names, 1))
            # An edited file is handed whatever it costs: with no landing in pieces yet, the reds
            # of landings may cost one second, the slowest entry's, and the edited files more.
            audit = (({}, None, 1) if changed is not None
                     else (dict.fromkeys(names, {"landings": 1}), len(names), 1))
            with (patch.object(gitcall, "declared_suite", return_value=CUT),
                  patch.object(suite_times, "handed", return_value=times),
                  patch.object(suite_times, "origins", return_value=dict.fromkeys(changed or ())),
                  patch.object(history, "test_audit", return_value=audit),
                  patch.object(gitcall, "git", side_effect=git),
                  patch.object(deliver, "turn_path", return_value=wt / "turn"),
                  patch.object(land, "red_tests", return_value=red)):
                return round_tests.chosen(lp)

    def test_holds_its_file_and_no_other(self):
        # The record's name of each file it leads to: with `./`, through a directory, through a
        # link.
        names = {"./t/a.sh": "t/a.sh", "t/sub/../b.sh": "t/b.sh", "t/link/../a.sh": "other/a.sh"}
        for red, held in (([], []),
                          (["t/a.sh"], ["t/a.sh"]),
                          (["t/a.sh::case"], ["t/a.sh"]),
                          (["./t/a.sh"], ["t/a.sh"]),
                          (["./t/a.sh::case[x#y]"], ["t/a.sh"]),
                          (["t/sub/../a.sh"], ["t/a.sh"]),
                          (["t/link/../a.sh"], ["other/a.sh"]),
                          (["t/also.sh"], ["t/a.sh"]),
                          # the checkout has no t/gone: no file's name
                          (["t/gone/../a.sh"], []),
                          # a block: the change's tree holds a file so named, the target's none
                          (["t/a.sh#3"], ["t/a.sh"]),
                          # a file in the target's tree, none in the change's: no block of t/a.sh
                          (["t/a.sh#b.sh"], []),
                          (["t/a.sh#b.sh::case"], []),
                          (["./t/a.sh#b.sh#3"], []),
                          # a part named like a path is no path to t/a.sh
                          (["t/b.sh::x/../a.sh"], ["t/b.sh"]),
                          (list(names.values()), list(names.values()))):
            left = sorted(name for name, file in names.items() if file not in held)
            for changed in (list(names.values()), None):
                with self.subTest(red=red, changed=changed):
                    self.assertEqual(self.chosen(red, names, changed),
                                     (CUT, left) if left else None)

    def test_holds_a_part_by_itself_or_by_all_of_its_file(self):
        # Read as paths, the first and the last would both be t/z].
        names = mine, beside, _ = "t/a.sh::case[x/../z]", "t/a.sh::other", "t/b.sh::case[y/../z]"
        for red, held in (([f"./{mine}"], [mine]),          # that part alone, however spelled
                          (["./t/a.sh"], [mine, beside]),   # the file whole
                          (["t/a.sh#3"], [mine, beside])):  # a block of it
            with self.subTest(red=red):
                self.assertEqual(self.chosen(red, names), (CUT, sorted(set(names) - set(held))))

    def test_the_change_edits_a_link_by_its_own_path_or_by_its_file(self):
        names = "t/a.sh", "t/also.sh", "t/b.sh"
        self.assertEqual(self.chosen([], names, ["t/also.sh"]), (CUT, ["t/also.sh"]))
        self.assertEqual(self.chosen([], names, ["t/a.sh"]), (CUT, ["t/a.sh", "t/also.sh"]))


if __name__ == "__main__":
    unittest.main()
