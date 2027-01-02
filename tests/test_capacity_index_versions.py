"""Cleanup keeps both versions when a staged edit has another change on disk."""

import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_checkout_removal_keeps_work as removal
from agentkit import gitcall, record, worktrees

BYTES_NAME = os.fsdecode(b"caf\xe9.md")


def _stage(test, wt, path, content):
    (wt / path).parent.mkdir(parents=True, exist_ok=True)
    (wt / path).write_text(f"{content}\n")
    test.git(wt, "add", "--", path)


def _disk_state(target):
    if target.is_dir():
        return sorted((p.relative_to(target), p.read_bytes()) for p in target.rglob("*") if p.is_file())
    return target.read_bytes() if target.exists() else None


def _to_dir(target):
    target.unlink()
    target.mkdir()
    (target / "child.txt").write_text("child\n")


def _setup_dual(test, wt, case):
    if case in ("dir-to-file", "staged-file-to-dir"):
        _stage(test, wt, "dir/sub.txt", "base-dir")
        test.git(wt, "commit", "-qm", "Track dir")
        if case == "dir-to-file":
            _stage(test, wt, "dir/sub.txt", "staged-dir")
            shutil.rmtree(wt / "dir")
            (wt / "dir").write_text("disk-file\n")
            return "dir/sub.txt", "staged-dir"
        shutil.rmtree(wt / "dir")
        _stage(test, wt, "dir", "staged-file")
        _to_dir(wt / "dir")
        return "dir", "staged-file"
    if case == "rename-edited":
        test.git(wt, "mv", "tracked.txt", "moved.txt")
        (wt / "moved.txt").write_text("disk-moved\n")
        return "moved.txt", "base"
    if case == "attr-autocrlf":
        test.git(wt, "config", "core.autocrlf", "input")
        _stage(test, wt, ".gitattributes", "tracked.txt -text")
        test.git(wt, "commit", "-qm", "Track attrs")
        _stage(test, wt, "tracked.txt", "staged")
        test.git(wt, "update-index", "--assume-unchanged", "tracked.txt")
        (wt / ".gitattributes").unlink()
        (wt / "tracked.txt").write_bytes(b"staged\r\n")
        return "tracked.txt", "staged"
    path = "new.txt" if case.startswith("new-") else BYTES_NAME if case == "bytes-name" else "tracked.txt"
    _stage(test, wt, path, "staged")
    if case in ("assume-unchanged", "skip-worktree", "split-index"):
        test.git(wt, "update-index", "--skip-worktree" if case == "skip-worktree" else "--assume-unchanged", path)
    if case == "split-index":
        test.git(wt, "update-index", "--split-index")
        test.git(wt, "config", "splitIndex.maxPercentChange", "0")
        test.git(wt, "config", "splitIndex.sharedIndexExpire", "now")
    if case in ("delete-working-copy", "new-deleted"):
        (wt / path).unlink()
    elif case in ("file-to-dir", "new-to-dir"):
        _to_dir(wt / path)
    else:
        (wt / path).write_text("base\n" if case == "write-original-back" else "disk\n")
    return path, "staged"


DUAL_CASES = (
    "tracked-edit", "write-original-back", "delete-working-copy", "file-to-dir", "dir-to-file",
    "staged-file-to-dir", "new-edit", "new-deleted", "new-to-dir", "rename-edited",
    "assume-unchanged", "skip-worktree", "split-index", "attr-autocrlf", "bytes-name")


class IndexVersions(unittest.TestCase):
    setUp = removal.CheckoutRemoval.setUp
    git = removal.CheckoutRemoval.git
    checkout = removal.CheckoutRemoval.checkout

    def _checkout(self, name, merged):
        return self.checkout(name, state="pass" if merged else "stopped",
                             verdict="PASS" if merged else None, merged=merged)

    def _assert_held(self, directory, wt, state, path, staged_text, merged, env=None):
        tip = self.git(self.repo, "rev-parse", state["branch"])
        index_before = gitcall.git_bytes(wt, "ls-files", "--stage", "-z")
        disk_before = _disk_state(wt / path.split("/")[0])
        logs = []
        with patch.dict(os.environ, env or {}):
            worktrees.settle_run(state, directory, logs.append)
        self.assertTrue(wt.exists(), logs)
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), tip)
        self.assertEqual(gitcall.git_bytes(wt, "ls-files", "--stage", "-z"), index_before)
        self.assertEqual(gitcall.git_bytes(wt, "show", f":{path}").strip(), staged_text)
        self.assertEqual(_disk_state(wt / path.split("/")[0]), disk_before)
        self.assertEqual((wt / "other.txt").read_text(), "other\n")
        self.assertTrue(any(line.startswith(f"WARN left worktree {wt}:") for line in logs), logs)
        if not merged:
            self.assertTrue(record.read_state(directory)["checkout_kept"])
        for key in ("diff.orderFile", "core.autocrlf", "splitIndex.maxPercentChange", "splitIndex.sharedIndexExpire"):
            self.git(self.repo, "config", "--unset-all", key, check=False)

    def test_controls_still_settle(self):
        expected = {"staged-same": ("tracked.txt", "staged"), "move": ("moved.txt", "base"),
                    "intent-to-add": ("draft.txt", "draft2"), "sparse-index": ("src/tracked.txt", "staged")}
        for case in ("staged-same", "move", "intent-to-add", "sandbox-junk", "git-rm", "sparse-index"):
            for merged in (False, True):
                with self.subTest(case=case, merged=merged):
                    directory, wt, state = self._checkout(f"ctrl-{case}-{'m' if merged else 's'}", merged)
                    if case == "sparse-index":
                        for folder in ("docs", "src"):
                            _stage(self, wt, f"{folder}/tracked.txt", "base")
                        self.git(wt, "commit", "-qm", "Track dirs")
                        self.git(wt, "sparse-checkout", "set", "--cone", "--sparse-index", "src")
                        _stage(self, wt, "src/tracked.txt", "staged")
                    elif case == "staged-same":
                        _stage(self, wt, "tracked.txt", "staged")
                    elif case == "move":
                        self.git(wt, "mv", "tracked.txt", "moved.txt")
                    elif case == "intent-to-add":
                        (wt / "draft.txt").write_text("draft\n")
                        self.git(wt, "add", "-N", "draft.txt")
                        (wt / "draft.txt").write_text("draft2\n")
                    elif case == "sandbox-junk":
                        (wt / "venv").symlink_to(self.root)
                        self.git(wt, "add", "venv")
                        (wt / "venv").unlink()
                        (wt / "venv").symlink_to(wt)
                    else:
                        self.git(wt, "rm", "-q", "deleted.txt")
                    (wt / "other.txt").write_text("other\n")
                    worktrees.settle_run(state, directory, lambda _: None)
                    self.assertEqual(wt.exists(), merged)
                    if merged:
                        self.assertEqual((wt / "other.txt").read_text(), "other\n")
                        self.assertTrue(self.git(self.repo, "branch", "--list", state["branch"]))
                    else:
                        branch = state["branch"]
                        self.assertFalse(record.read_state(directory).get("checkout_kept"))
                        self.assertEqual(self.git(self.repo, "show", f"{branch}:other.txt"), "other")
                        if case in expected:
                            self.assertEqual(self.git(self.repo, "show", f"{branch}:{expected[case][0]}"), expected[case][1])
                        elif case == "sandbox-junk":
                            self.assertNotIn("venv", self.git(self.repo, "ls-tree", "--name-only", branch).splitlines())

    def test_staged_non_utf8_and_cr_artifacts_still_settle(self):
        for label, name in (("non-utf8", BYTES_NAME), ("carriage-return", "report\r.txt")):
            with self.subTest(label=label):
                directory, wt, state = self._checkout(f"art-{label}", merged=False)
                (wt / name).write_text("generated\n")
                state["artifacts"] = gitcall.dirty_paths(wt, check=True)
                record.save_state(directory, state)
                self.git(wt, "add", "--", name)
                (wt / "other.txt").write_text("worker\n")
                worktrees.settle_run(state, directory, lambda _: None)
                self.assertFalse(wt.exists() or record.read_state(directory).get("checkout_kept"))
                self.assertEqual(self.git(self.repo, "show", f"{state['branch']}:other.txt"), "worker")
                self.assertNotIn(name, gitcall.git_bytes(self.repo, "ls-tree", "--name-only", "-z", state["branch"]).split("\0"))

    def test_deliberate_removal_and_dual_versions(self):
        _, wt, state = self._checkout("deliberate", merged=False)
        _setup_dual(self, wt, "tracked-edit")
        self.assertTrue(worktrees.drop_checkout(state, lambda _: None, keep_branch=False))
        self.assertFalse(wt.exists())
        for case in DUAL_CASES:
            for merged in (False, True):
                with self.subTest(case=case, merged=merged):
                    directory, wt, state = self._checkout(f"dual-{case}-{'m' if merged else 's'}", merged)
                    path, staged_text = _setup_dual(self, wt, case)
                    (wt / "other.txt").write_text("other\n")
                    env = None
                    if case == "write-original-back":
                        if merged:
                            self.git(wt, "config", "diff.orderFile", "missing-order-file")
                        env = {"GIT_INDEX_FILE": str(self.root / f"clean-index-{merged}")}
                        gitcall.git(wt, "read-tree", "HEAD", env=env)
                    self._assert_held(directory, wt, state, path, staged_text, merged, env=env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
