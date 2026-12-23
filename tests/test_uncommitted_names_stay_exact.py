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
from agentkit import gitcall, machine_turn, worktrees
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
                with gitcall.leftover_tree(repo.path) as (tree, _index):
                    self.sweep(repo)
                self.assertEqual(repo.git("rev-parse", "HEAD^{tree}"), tree)
                self.assertEqual(gitcall.git_bytes(repo.path, "ls-tree", "-rz", "--name-only",
                                                   "HEAD", "venv"), f"venv/{other}\0")

    def test_a_machine_gets_only_the_file_named(self):
        repo = Rig(self.home, files={OTHER: "old"})
        (repo.path / ICON).write_text("work")
        out, parcel = self.home.root / "out", io.BytesIO()
        out.mkdir()
        with patch.object(machine_turn, "AK", ()), tarfile.open(fileobj=parcel, mode="w") as tar:
            machine_turn._parcel(tar, ("acme", {}), repo.path, out, self.home.env, self.home.path, [], [])
        parcel.seek(0)
        with tarfile.open(fileobj=parcel) as tar:
            self.assertEqual(tar.extractfile("paths").read(), ICON.encode() + b"\0")
            self.assertEqual([name for name in tar.getnames() if name.startswith("dirty/")],
                             [f"dirty/{ICON}"])

    def test_a_name_that_is_no_text_is_told_to_a_strict_stream(self):
        repo, name = Rig(self.home), os.fsdecode(b"caf\xe9")
        repo.git("checkout", "-q", "-b", "fix-api")
        (repo.path / name).write_text("work")
        terminal = io.TextIOWrapper(io.BytesIO(), "utf-8", write_through=True)
        with redirect_stdout(terminal):
            gitcall.commit_leftovers(repo.path, gitcall.say, set(), {"title": "fix api"})
        self.assertIn(b"executor changes: caf\\xe9\n", terminal.buffer.getvalue())
        self.assertEqual(repo.git("show", f"HEAD:{name}"), "work")
        repo.git("init", "-q", f"{name}-api")
        state = {"repo": str(repo.path), "branch": "fix-api"}
        self.assertFalse(worktrees.preserve_checkout(state, repo.path, self.logs.append))
        self.assertIn(b"caf\\xe9-api/ is a repository of its own", self.logs[-1].encode())


if __name__ == "__main__":
    unittest.main()
