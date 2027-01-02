"""Every listing of a checkout's uncommitted files names each as git has it.

Text mode read a Mac's folder icon, `Icon\\r`, as `Icon\\n`, another file: that one was unstaged in
its place, the icon never reached the branch, and a machine taking a model turn cleared the wrong
file away.  A name that is a pattern for its neighbour, `draft[1].txt`, takes only itself too.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
import tarfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, gc, gitcall, machine_turn, worktrees
from fixtures.akbin import Home
from fixtures.gitrig import Rig

ICON, OTHER = "Icon\r", "Icon\n"


class UncommittedNames(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        self.enterContext(patch.dict(os.environ, self.home.env, clear=True))
        self.logs = []

    def sweep(self, repo):
        gitcall.commit_leftovers(repo.path, self.logs.append, set(), {"title": "fix api"})

    def test_the_sweep_takes_only_the_file_named(self):
        for number, (name, other) in enumerate((("draft[1].txt", "draft1.txt"), (ICON, OTHER))):
            with self.subTest(name):
                repo = Rig(self.home, f"acme-{number}",
                           files={f"venv/{name}": "old", f"venv/{other}": "old", other: "old"})
                for path in (name, other):
                    (repo.path / "venv" / path).write_text("staged")
                    repo.git("--literal-pathspecs", "add", f"venv/{path}")
                (repo.path / "venv" / other).write_text("old")      # its edit is in the index alone
                (repo.path / name).write_text("work")
                self.sweep(repo)
                self.assertEqual([repo.git("show", ref) for ref in (
                    f"HEAD:{name}", f":venv/{name}", f":venv/{other}")], ["work", "old", "staged"])
                repo.git("--literal-pathspecs", "rm", "-qf", "--cached", f"venv/{name}")
                with gitcall.leftover_commit(repo.path) as (head, _index):
                    self.sweep(repo)
                self.assertEqual(repo.git("rev-parse", "HEAD^{tree}"), repo.git("rev-parse", f"{head}^{{tree}}"))
                self.assertEqual(gitcall.git_bytes(repo.path, "ls-tree", "-rz", "--name-only",
                                                   "HEAD", "venv"), f"venv/{other}\0")

    def test_a_machine_gets_only_the_file_named(self):
        raw = os.fsdecode(b"caf\xe9")
        repo = Rig(self.home, files={OTHER: "old"})
        for name in (ICON, raw):
            (repo.path / name).write_text("work")
        out, parcel = self.home.root / "out", io.BytesIO()
        out.mkdir()
        with patch.object(machine_turn, "AK", ()), tarfile.open(fileobj=parcel, mode="w") as tar:
            machine_turn._parcel(tar, ("acme", {}), repo.path, out, self.home.env, self.home.path, [], [])
        parcel.seek(0)
        with tarfile.open(fileobj=parcel) as tar:
            self.assertEqual(tar.extractfile("paths").read(), ICON.encode() + b"\0" + b"caf\xe9\0")
            self.assertEqual([name for name in tar.getnames() if name.startswith("dirty/")],
                             [f"dirty/{ICON}", f"dirty/{raw}"])

    def test_a_name_that_is_no_text_is_told_to_a_strict_stream(self):
        repo, name = Rig(self.home), os.fsdecode(b"caf\xe9")
        repo.git("checkout", "-q", "-b", "fix-api")
        (repo.path / name).write_text("work")
        terminal = io.TextIOWrapper(io.BytesIO(), "utf-8", write_through=True)
        with redirect_stdout(terminal):
            gitcall.commit_leftovers(repo.path, gitcall.say, set(), {"title": "fix api"})
        self.assertIn(b"executor changes: caf\\xe9\n", terminal.buffer.getvalue())
        self.assertEqual(repo.git("show", f"HEAD:{name}"), "work")
        plain = io.TextIOWrapper(io.BytesIO(), "ascii", write_through=True)
        with redirect_stdout(plain):
            gitcall.say(f"\u0142 {name}")
        self.assertIn(b" \\u0142 caf\\xe9\n", plain.buffer.getvalue())
        repo.git("init", "-q", f"{name}-api")
        state = {"repo": str(repo.path), "branch": "fix-api"}
        self.assertFalse(worktrees.preserve_checkout(state, repo.path, self.logs.append))
        self.assertIn(b"caf\\xe9-api/ is a repository of its own", self.logs[-1].encode())
        # Move the first nested repo out so directory order cannot name it again below.
        (repo.path / f"{name}-api").rename(self.home.root / f"{name}-api")
        (repo.path / f"{name}-sub" / "tracked.txt").parent.mkdir()
        (repo.path / f"{name}-sub" / "tracked.txt").write_text("base")
        repo.git("add", f"{name}-sub/tracked.txt")
        repo.git("commit", "-qm", "track subdir")
        repo.git("init", "-q", f"{name}-sub")
        state_dir = self.home.path / ".agentkit" / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        with patch.object(config, "STATE", state_dir):
            self.assertFalse(worktrees.preserve_checkout(state, repo.path, gc.record_gc))
        self.assertIn(b"caf\\xe9-sub/ is a repository of its own",
                      (state_dir / "gc.log").read_bytes())
        # A git call that stops or fails on a non-text name spells it out in its exception too.
        with patch.object(gitcall, "tool_run", return_value=(128, "", "terminal prompts disabled")):
            with self.assertRaises(gitcall.Stopped) as stopped:
                gitcall.git_out(repo.path, "check-ignore", "-q", "--", f"./{name}")
        self.assertIn(b"./caf\\xe9 stopped in ", str(stopped.exception).encode())
        with self.assertRaises(config.Error) as failed:
            gitcall.git(repo.path, "update-index", "--add", "--cacheinfo", "100644", "0" * 40, name)
        self.assertIn(b"caf\\xe9 failed in ", str(failed.exception).encode())

    def test_cleanup_and_reviewer_keep_exact_names(self):
        repo = Rig(self.home, files={ICON: "base\n", OTHER: "base\n"})
        repo.git("checkout", "-q", "-b", "fix-api")
        (repo.path / ICON).write_text("work\n")
        state = {"repo": str(repo.path), "branch": "fix-api", "title": "fix api"}
        with patch.dict(os.environ, {"GIT_LITERAL_PATHSPECS": "1"}):
            self.assertTrue(worktrees.preserve_checkout(state, repo.path, self.logs.append))
        self.assertEqual([repo.git("show", f"HEAD:{n}") for n in (ICON, OTHER)], ["work", "base"])
        repo.git("checkout", "-q", "-b", "side", "HEAD~1")
        (repo.path / ICON).write_text("side\n")
        repo.git("commit", "-qam", "side edit")
        repo.git("checkout", "-q", "fix-api")
        out = self.home.root / "round-1" / "reviewer"
        out.mkdir(parents=True)
        with gitcall.reviewer_changes(repo.path, out, self.logs.append):
            gitcall.git_out(repo.path, "merge", "--no-edit", "side")
        patch_text = (out.parent / "reviewer-changes.patch").read_text()
        self.assertIn('# unmerged stage 3\ndiff --git "a/Icon\\r" "b/Icon\\r"', patch_text)
        self.assertNotIn('"b/Icon\\n"', patch_text)
        self.assertIn("WARN undid reviewer changes:", self.logs[-1])


if __name__ == "__main__":
    unittest.main()
