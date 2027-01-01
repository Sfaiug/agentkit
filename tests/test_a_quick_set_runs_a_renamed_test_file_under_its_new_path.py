"""A quick set hands a test file the change renames (edited or not) under its new path as git
names it where the time record names its old path as git does, whole or in parts, and leaves it out
where the target is red now on that old name or a test of it.  Other spellings of the old path
(`./`, `//`, `..`, a link) are left unhanded. New tests can follow a timed peer's spelling.
In-process against `round_tests.chosen` with real git commits for `suite_times.origins`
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
          patch.object(history, "round_audit", return_value=(reds or {}, [])),
          patch.object(deliver, "turn_path", return_value=wt / "turn"),
          patch.object(land, "red_tests", return_value=list(red))):
        return round_tests.chosen(lp)


class RenamedTestFileInQuickSet(unittest.TestCase):
    def test_a_regular_test_replacing_a_link_joins_the_set_but_not_the_reverse(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        peer, new, link = "tests/test_price.py", "tests/test_volume.py", "tests/test_alias.py"
        held = "tests/test_discount.py"
        setup = "import unittest\nfrom shop import price, volume\n\nclass Shop(unittest.TestCase):\n"
        discount = setup + "    def test_discount(self): assert price(2) == 10\n"
        wt, _ = _repo(tmp, {peer: BODY, link: BODY, held: discount})
        (wt / new).symlink_to("test_price.py")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-qm", "link to price")
        base = _git(wt, "rev-parse", "HEAD")
        (wt / new).unlink()
        (wt / new).write_text(setup + "    def test_bulk(self): assert volume(100) == 900\n")
        (wt / link).unlink()
        (wt / link).symlink_to("test_price.py")
        # Git calls the shared setup a copy once the failing test is edited too.
        (wt / held).write_text(discount.replace("10", "11"))
        _git(wt, "commit", "-qam", "test volume directly")
        self.assertEqual(_chosen(wt, base, {peer: 1}), (LINE, [new, peer]))
        self.assertEqual(_chosen(wt, base, {peer: 1}, red=[new]), (LINE, [peer]))
        self.assertEqual(_chosen(wt, base, {peer: 1, held: 1}, red=[held]), (LINE, [new, peer]))

        (wt / held).write_text(discount)
        _git(wt, "mv", held, "tests/test_offer.py")
        _git(wt, "commit", "-qam", "move the failing test elsewhere")
        self.assertEqual(_chosen(wt, base, {peer: 1, held: 1}, red=[held]), (LINE, [new, peer]))

    def test_renaming_a_held_test_onto_its_link_keeps_it_out(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        old, new, peer = "old/test_price.py", "tests/test_price.py", "tests/test_volume.py"
        wt, _ = _repo(tmp, {old: "def test_1(): assert False\n", peer: "def test_volume(): pass\n"})
        (wt / new).symlink_to("../" + old)
        _git(wt, "add", new)
        _git(wt, "commit", "-qm", "link to price")
        base = _git(wt, "rev-parse", "HEAD")
        (wt / new).unlink()
        _git(wt, "mv", old, new)
        _git(wt, "commit", "-qam", "finish the rename")
        times = {old: 1, peer: 1}
        self.assertEqual(_chosen(wt, base, times), (LINE, [new, peer]))
        for prefix in ("", "./"):
            record = {prefix + path: cost for path, cost in times.items()}
            for held in (old, old + "::test_1"):
                self.assertEqual(_chosen(wt, base, record, red=[prefix + held]), (LINE, [prefix + peer]))

        (wt / old).symlink_to("../" + new)
        _git(wt, "add", old)
        _git(wt, "commit", "-qm", "keep a compatibility link")
        self.assertEqual(_chosen(wt, base, times, red=[old]), (LINE, [peer]))
        (wt / old).unlink()
        (wt / old).write_text('"""Tests moved to tests.test_price."""\nfrom tests.test_price import *\n')
        _git(wt, "commit", "-qam", "keep a forwarding module")
        self.assertEqual(_chosen(wt, base, times, red=[old]), (LINE, [peer]))
        (wt / old).write_text("def test_other(): pass\n")
        _git(wt, "commit", "-qam", "reuse the old name")
        self.assertEqual(_chosen(wt, base, times, red=[old]), (LINE, [peer]))

    def test_only_new_tests_beside_timed_tests_join_the_edits_without_spending_time(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        peer, new = "tests/test_price.py", "tests/test_volume.py"
        wt, base = _repo(tmp, {peer: BODY, "tests/test_edit.py": BODY, "other/runner.py": BODY})
        for path in (new, "tests/test_edit.py", "tests/test_other.js", "tests/helper.py",
                     "tests/test_a b.py", "tests/test_a::b.py", "tests/test_a#b.py", "other/test_x.py"):
            (wt / path).write_text("def test_bulk(): assert False\n")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-qm", "add tests")
        self.assertIsNone(_chosen(wt, base, {}))
        case = "./" + peer + "::test_1"
        times = {case: round_tests.LONGEST, "other/runner.py": round_tests.LONGEST + 1}
        self.assertEqual(_chosen(wt, base, times), (LINE, ["./" + new, case]))
        for held in ("./" + new, "./" + new + "::test_bulk"):
            self.assertEqual(_chosen(wt, base, times, red=[held]), (LINE, [case]))
        self.assertEqual(_chosen(wt, base, times | {new: 1}), (LINE, [new, case]))
        mixed = times | {peer: round_tests.LONGEST + 1}
        self.assertEqual(_chosen(wt, base, mixed), (LINE, [case]))
        # A checkout link can't stand in for the committed file.
        (wt / new).unlink()
        (wt / new).hardlink_to(wt / peer)
        self.assertEqual(_chosen(wt, base, times), (LINE, [case]))
        (wt / new).unlink()
        (wt / new).symlink_to("test_price.py")
        self.assertEqual(_chosen(wt, base, times), (LINE, [case]))

    def test_only_timed_peers_present_on_head_count(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        gone, peer = "old/test_gone.py", "test_peer.py"
        wt, base = _repo(tmp, {gone: BODY})
        (wt / gone).unlink()
        for path in ("old/test_new.py", peer, "test_added.py"):
            (wt / path).write_text("pass\n")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-qm", "replace old tests")
        # A generated file can revive a stale timing on disk alone.
        (wt / gone).write_text(BODY)
        times = {gone: round_tests.LONGEST + 1, peer: 1}
        self.assertEqual(_chosen(wt, base, times), (LINE, ["test_added.py", peer]))

        read = gitcall.git_bytes

        def unavailable(cwd, *args, **kw):
            if "ls-tree" in args:
                raise OSError
            return read(cwd, *args, **kw)

        with patch.object(gitcall, "git_bytes", unavailable):
            self.assertEqual(_chosen(wt, base, times), (LINE, [peer]))

    def test_replacements_cannot_turn_a_rename_or_a_link_into_a_new_test(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        peer, old = "tests/test_peer.py", "test_old.py"
        new, link = "tests/test_new.py", "tests/test_link.py"
        wt, base = _repo(tmp, {peer: BODY, old: BODY})
        _git(wt, "mv", old, "tests/test_moved.py")
        (wt / new).write_text("pass\n")
        (wt / link).symlink_to("test_peer.py")
        _git(wt, "add", "-A")
        _git(wt, "commit", "-qm", "move and add tests")
        _git(wt, "config", "core.symlinks", "false")
        (wt / link).unlink()
        _git(wt, "checkout", "--", link)
        self.assertFalse((wt / link).is_symlink())
        _git(wt, "config", "core.symlinks", "true")
        (wt / old).write_text(BODY)
        _git(wt, "add", old, link)
        replacement = _git(wt, "commit-tree", _git(wt, "write-tree"), "-p", base, "-m", "copy")
        _git(wt, "replace", "HEAD", replacement)
        with patch.dict(os.environ, GIT_GLOB_PATHSPECS="1"):
            os.environ.pop("GIT_NO_REPLACE_OBJECTS", None)
            self.assertEqual(_chosen(wt, base, {peer: 1, old: 1}, red=[old]), (LINE, [new, peer]))

    def _renamed_repo(self, edit=True):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="ak-renamed-"))
        wt, base = _repo(tmp, {"tests/test_old.py": BODY})
        _git(wt, "mv", "tests/test_old.py", "tests/test_new.py")
        if edit:
            (wt / "tests/test_new.py").write_text(BODY + "def test_more():\n    pass\n")
        _git(wt, "commit", "-qam", "rename")
        self.assertEqual(suite_times.origins(wt, base), {"tests/test_new.py": "tests/test_old.py"})
        return wt, base

    def test_renamed_file_edited_or_not_is_handed_under_new_path(self):
        record = {"tests/test_old.py": 1.5}
        for edit in (True, False):
            with self.subTest(edit=edit):
                wt, base = self._renamed_repo(edit=edit)
                self.assertEqual(_chosen(wt, base, record), (LINE, ["tests/test_new.py"]))

    def test_renamed_file_timed_in_parts_is_handed_whole_under_new_path(self):
        wt, base = self._renamed_repo()
        record = {"tests/test_old.py::test_1": 0.5}
        self.assertEqual(_chosen(wt, base, record), (LINE, ["tests/test_new.py"]))

    def test_renamed_file_held_red_by_old_name_or_part_is_left_out(self):
        wt, base = self._renamed_repo()
        record = {"tests/test_old.py": 1.5}
        for red in (("tests/test_old.py",), ("tests/test_old.py::test_3",)):
            with self.subTest(red=red):
                self.assertIsNone(_chosen(wt, base, record, red=red))

    def test_renamed_file_with_non_git_spelling_in_record_is_left_unhanded(self):
        wt, base = self._renamed_repo()
        os.symlink("tests", wt / "link")
        for spelling in ("./tests/test_old.py", "tests//test_old.py",
                         "tests/../tests/test_old.py", "link/test_old.py"):
            with self.subTest(spelling=spelling):
                record = {spelling: 1.5}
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
