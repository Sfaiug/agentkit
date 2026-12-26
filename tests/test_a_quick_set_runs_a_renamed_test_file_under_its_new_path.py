"""A quick set hands a test file the change renames (edited or not) under its new path as git
names it where the time record names its old path as git does, whole or in parts, and leaves it out
where the target is red now on that old name or a test of it.  Other spellings of the old path
(`./`, `//`, `..`, a link) are left unhanded; files added or edited in place keep their existing
matching.  In-process against `round_tests.chosen` with real git commits for `suite_times.origins`
and stubbed time record, history and target.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import deliver, gitcall, history, land, round_tests, suite_times

LINE = "sh suite.sh"
BODY = "".join(f"def test_{n}():\n    assert {n} == {n}\n\n" for n in range(12))


def _git(wt, *args):
    return subprocess.run(
        ["git", "-C", str(wt), *args], check=True, capture_output=True, text=True).stdout.strip()


def _repo(tmp, files):
    wt = Path(tmp)
    _git(wt, "init", "-q")
    _git(wt, "config", "user.email", "dev@example.com")
    _git(wt, "config", "user.name", "dev")
    for rel, content in files.items():
        path = wt / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "base")
    return wt, _git(wt, "rev-parse", "HEAD")


def _chosen(wt, base, record, red=(), reds=None):
    lp = SimpleNamespace(wt=wt, scratch=False, upstream="origin/main", base_sha=base,
                         state={"repo": "/acme", "worktree": str(wt), "target_sha": base})
    with (patch.object(gitcall, "declared_suite", return_value=LINE),
          patch.object(suite_times, "snapshot", return_value=("acme", json.dumps(record))),
          patch.object(history, "round_audit", return_value=(reds or {}, None, [])),
          patch.object(deliver, "turn_path", return_value=wt / "turn"),
          patch.object(land, "red_tests", return_value=list(red))):
        return round_tests.chosen(lp)


class RenamedTestFileInQuickSet(unittest.TestCase):
    def _renamed_repo(self, edit=True):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="ak-renamed-"))
        wt, base = _repo(tmp, {
            "tests/test_old.py": BODY,
            "tests/test_other.py": "unrelated\n",
        })
        _git(wt, "mv", "tests/test_old.py", "tests/test_new.py")
        if edit:
            (wt / "tests/test_new.py").write_text(BODY + "def test_more():\n    pass\n")
        _git(wt, "commit", "-qam", "rename")
        self.assertEqual(suite_times.origins(wt, base), {"tests/test_new.py": "tests/test_old.py"})
        return wt, base

    def test_renamed_file_edited_or_not_is_handed_under_new_path(self):
        record = {"tests/test_old.py": 1.5, "tests/test_other.py": 2.0}
        for edit in (True, False):
            with self.subTest(edit=edit):
                wt, base = self._renamed_repo(edit=edit)
                self.assertEqual(_chosen(wt, base, record), (LINE, ["tests/test_new.py"]))

    def test_a_file_that_left_its_test_name_and_folder_is_a_helper(self):
        # The suite would not name it as run, which reads as red in every round.
        related = "tests/test_checkout.py"
        for old, new, helper in (("tests/test_cart.py", "tests/fixtures/cart.py", True),
                                 ("tests/test_cart.py", "tests/unit/test_cart.py", False),
                                 ("tests/test_cart.py", "tests/testCart.py", False),
                                 ("tests/test_cart.sh", "tests/basket.sh", False),
                                 ("tests/cart.sh", "tests/shop/cart.sh", False)):
            tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="ak-renamed-"))
            wt, base = _repo(tmp, {old: BODY + "quantity = 2\n", related: "quantity = 2\n"})
            (wt / new).parent.mkdir(exist_ok=True)
            _git(wt, "mv", old, new)
            _git(wt, "commit", "-qm", "rename")
            # A time or a failure an earlier file left at the new path changes nothing.
            for stale in (None, new, f"./{new}", f"{new}::test_1") if helper else (None,):
                with self.subTest(new=new, stale=stale):
                    left = {stale: 0.5} if stale else {}
                    # A helper's words choose the test that shares them.
                    self.assertEqual(
                        _chosen(wt, base, {old: 1.5, related: 1.0, **left},
                                reds={name: {"r1"} for name in left}),
                        (LINE, [related if helper else new]))
                    if helper:
                        self.assertIsNone(_chosen(wt, base, left))

    def test_renamed_file_timed_in_parts_is_handed_whole_under_new_path(self):
        wt, base = self._renamed_repo()
        record = {"tests/test_old.py::test_1": 0.5, "tests/test_other.py": 2.0}
        self.assertEqual(_chosen(wt, base, record), (LINE, ["tests/test_new.py"]))

    def test_renamed_file_held_red_by_old_name_or_part_is_left_out(self):
        wt, base = self._renamed_repo()
        record = {"tests/test_old.py": 1.5, "tests/test_other.py": 2.0}
        for red in (("tests/test_old.py",), ("tests/test_old.py::test_3",)):
            with self.subTest(red=red):
                self.assertIsNone(_chosen(wt, base, record, red=red))

    def test_renamed_file_with_non_git_spelling_in_record_is_left_unhanded(self):
        wt, base = self._renamed_repo()
        os.symlink("tests", wt / "link")
        for spelling in ("./tests/test_old.py", "tests//test_old.py",
                         "tests/../tests/test_old.py", "link/test_old.py"):
            with self.subTest(spelling=spelling):
                record = {spelling: 1.5, "tests/test_other.py": 2.0}
                self.assertIsNone(_chosen(wt, base, record))

    def test_in_place_edit_keeps_existing_spelling_beside_rename(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="ak-renamed-"))
        wt, base = _repo(tmp, {
            "tests/test_old.py": BODY,
            "tests/test_other.py": "def test_x():\n    pass\n",
        })
        _git(wt, "mv", "tests/test_old.py", "tests/test_new.py")
        (wt / "tests/test_other.py").write_text("def test_x():\n    assert True\n")
        _git(wt, "commit", "-qam", "rename and edit other")
        record = {"tests/test_old.py": 1.5, "./tests/test_other.py": 2.0}
        self.assertEqual(_chosen(wt, base, record),
                         (LINE, ["./tests/test_other.py", "tests/test_new.py"]))

    def test_stale_record_for_new_path_does_not_bypass_old_path_held_red(self):
        wt, base = self._renamed_repo()
        record = {"tests/test_old.py": 1.5, "tests/test_new.py": 2.0}
        reds = {"tests/test_new.py": {"r1", "r2", "r3"}}
        # Target is red on old test_old.py (now at test_new.py): a stale record or landing red
        # for test_new.py must not run it either as edited or as a landing stopper.
        self.assertIsNone(_chosen(wt, base, record, red=("tests/test_old.py",), reds=reds))
        # When not held red, test_new.py is handed once even if the record holds both names.
        self.assertEqual(_chosen(wt, base, record, reds=reds), (LINE, ["tests/test_new.py"]))

    def test_moved_dir_with_compatibility_symlink_never_hands_old_path_from_history(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="ak-renamed-"))
        old = "tests/legacy/test_widget.py"
        new = "tests/current/test_widget.py"
        wt, base = _repo(tmp, {old: BODY})
        _git(wt, "mv", "tests/legacy", "tests/current")
        (wt / "tests/legacy").symlink_to("current", target_is_directory=True)
        _git(wt, "add", "-A")
        _git(wt, "commit", "-qm", "move tests and keep a compatibility link")
        self.assertEqual(suite_times.origins(wt, base).get(new), old)
        self.assertTrue((wt / old).samefile(wt / new))
        # Landing history under the old path must not duplicate the renamed file under its old path.
        self.assertEqual(_chosen(wt, base, {old: 1.0}, reds={old: {"r1"}}),
                         (LINE, [new]))
        # Nor hand another part of it under the old path when the target is red on one part of it.
        self.assertIsNone(_chosen(wt, base, {f"{old}::test_1": 1.0},
                                  red=(f"{old}::test_2",),
                                  reds={f"{old}::test_1": {"r1"}}))


if __name__ == "__main__":
    unittest.main()
