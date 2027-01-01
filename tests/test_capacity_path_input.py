"""A worker stages the whole selection in one index update even when it cannot fit in argv."""

import errno
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import gitcall

LONG = [f"{i:04}-" + "x" * 190 for i in range(795)]


class PathInput(unittest.TestCase):
    def setUp(self):
        # Linux sizes argv from the stack limit. Keep the fixture small.
        stack = resource.getrlimit(resource.RLIMIT_STACK)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_STACK, stack)
        resource.setrlimit(resource.RLIMIT_STACK, (512 * 1024, stack[1]))
        with self.assertRaises(OSError) as too_big:
            subprocess.run(["true", *LONG])
        self.assertEqual(too_big.exception.errno, errno.E2BIG)

    def repo(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {"HOME": home.name, "PATH": os.environ["PATH"],
                                      "GIT_CONFIG_NOSYSTEM": "1"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        repo = Path(home.name) / "acme"
        repo.mkdir()
        gitcall.git(repo, "init", "-b", "main")
        gitcall.git(repo, "config", "user.name", "fixture")
        gitcall.git(repo, "config", "user.email", "fixture@localhost")
        return repo

    def index_env(self, repo, index):
        env = {}
        if index == "split":
            gitcall.git(repo, "update-index", "--split-index")
        if index == "private":
            env["GIT_INDEX_FILE"] = str(repo.parent / "index")
            gitcall.git(repo, "read-tree", "HEAD", env=env)
        return env

    def test_one_add_beyond_the_argument_limit(self):
        names = LONG + ["line\nbreak", "--all", ":(exclude)keep", "file*", "case", os.fsdecode(b"raw-\xff")]
        deleted = os.fsdecode(b"deleted\r\n-\xfe\r")

        for index in ("normal", "split", "private"):
            with self.subTest(index=index):
                repo = self.repo()
                (repo / deleted).touch()
                gitcall.git(repo, "add", deleted)
                gitcall.git(repo, "commit", "-m", "baseline", env=gitcall.STAMP)
                (repo / deleted).unlink()
                for name in names + ["file1", "CASE", "keep"]:
                    (repo / name).touch()

                env = self.index_env(repo, index)
                env["GIT_ICASE_PATHSPECS"] = "1"
                if index == "private":
                    gitcall.git(repo, "add", deleted, "keep")
                    before = (repo / ".git/index").read_bytes()

                hook = repo / ".git/hooks/post-index-change"
                hook.write_text("#!/bin/sh\necho changed >> .git/updates\n")
                hook.chmod(0o755)
                gitcall.add_paths(repo, [*names, deleted, "missing"], env=env)
                staged = gitcall.git_bytes(repo, "diff", "--cached", "--no-renames",
                                           "--name-only", "-z", env=env)
                self.assertEqual(set(staged.split("\0")[:-1]), {*names, deleted})
                self.assertEqual((repo / ".git/updates").read_text(), "changed\n")
                if index == "private":
                    self.assertEqual((repo / ".git/index").read_bytes(), before)

    def assert_c_locale_selection(self, repo, code):
        for name in (b"ordinary", b"raw-\xff"):
            (repo / os.fsdecode(name)).touch()

        env = dict(os.environ, LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0",
                   PYTHONPATH=sys.path[0])
        subprocess.run([sys.executable, "-c", code], cwd=repo, env=env, check=True)
        self.assertEqual(gitcall.git(repo, "ls-files", "-z", decode=bytes), b"ordinary\0raw-\xff\0")

    def test_absent_unencodable_name_keeps_selected_files(self):
        repo = self.repo()
        (repo / os.fsdecode(b"absent-\xc3\xa9")).touch()
        self.assert_c_locale_selection(repo, r"""
import os
from agentkit import gitcall

gitcall.add_paths(".", ["absent-\u00e9", "ordinary", os.fsdecode(b"raw-\xff")])
""")

    def test_unencodable_name_below_unreadable_directory(self):
        repo = self.repo()
        (repo / "locked/sub").mkdir(parents=True)
        self.assert_c_locale_selection(repo, r"""
import os
from agentkit import gitcall

lstat = os.lstat
def denied(path, **kw):
    if os.fsdecode(path) == "locked/sub":
        raise PermissionError
    return lstat(path, **kw)

os.lstat = denied
assert gitcall._restaged(".", "locked/sub/absent")
gitcall.add_paths(".", ["locked/sub/absent-\u00e9", "ordinary", os.fsdecode(b"raw-\xff")])
""")

    def test_staged_removal_beside_a_folded_name(self):
        old, removed, plain = "result\n", "gone\ufffd", "plain\n"
        neighbors = ["result\r", os.fsdecode(b"gone\xff"), "plain\r\n"]
        for index in ("normal", "split", "private"):
            with self.subTest(index=index):
                repo = self.repo()
                for name in [old, removed, plain, *neighbors, "worker", "lost\r", "lost\r\n"]:
                    (repo / name).write_bytes(os.fsencode(name))
                gitcall.git(repo, "add", ".")
                gitcall.git(repo, "commit", "-m", "baseline")
                env = self.index_env(repo, index)

                gitcall.git(repo, "mv", old, "renamed", env=env)
                gitcall.git(repo, "rm", removed, "lost\r", env=env)
                (repo / "lost\r\n").unlink()
                (repo / plain).unlink()
                for name in [*neighbors, "worker"]:
                    (repo / name).write_text("edited")

                gitcall.add_paths(repo, ["renamed", old, removed, plain, "worker"], env=env)
                staged = gitcall.git_bytes(repo, "diff", "--cached", "--no-renames",
                                           "--name-only", "-z", env=env)
                self.assertEqual(set(staged.split("\0")[:-1]),
                                 {"renamed", old, removed, plain, "worker", "lost\r"})

    def test_staged_submodule_removal_below_root_ignores_diff_settings(self):
        repo = self.repo()
        pkg = repo / "pkg"
        pkg.mkdir()
        old, neighbor = "result\n", "result\r"
        gitcall.git(repo, "commit", "--allow-empty", "-m", "module")
        commit = gitcall.git(repo, "rev-parse", "HEAD")
        gitcall.git(repo, "update-index", "--add", "--cacheinfo", "160000", commit, "pkg/" + old)
        for name in (neighbor, "worker", "order"):
            (pkg / name).write_text("before")
        gitcall.git(pkg, "add", neighbor, "worker", "order")
        gitcall.git(repo, "commit", "-m", "baseline")
        gitcall.git(repo, "config", "diff.ignoreSubmodules", "all")
        gitcall.git(repo, "config", "diff.orderFile", "pkg/order")
        gitcall.git(pkg, "update-index", "--force-remove", old)
        (pkg / "order").unlink()
        (pkg / "worker").write_text("after")
        (pkg / neighbor).write_text("unselected")

        gitcall.add_paths(pkg, [old, "order", "worker"])
        self.assertEqual(gitcall.git_bytes(pkg, "ls-files", "-z"), neighbor + "\0worker\0")
        self.assertEqual(gitcall.git(repo, "show", ":pkg/worker"), "after")
        self.assertEqual(gitcall.git(repo, "show", ":pkg/" + neighbor), "before")

    def test_one_unstage_and_one_removal_beyond_the_argument_limit(self):
        for change in ("added", "deleted", "both"):
            with self.subTest(change=change):
                repo = self.repo()
                (repo / "app.py").write_text("value = 1\n")
                old = [f"node_modules/old/{name}" for name in LONG] * (change != "added")
                new = [f"node_modules/new/{name}" for name in LONG] * (change != "deleted")
                for name in old + new:
                    (repo / name).parent.mkdir(parents=True, exist_ok=True)
                    (repo / name).touch()
                gitcall.git(repo, "add", "app.py", *["node_modules/old"] * bool(old))
                gitcall.git(repo, "commit", "-m", "baseline")
                if old:
                    gitcall.git(repo, "rm", "-r", "-q", "--cached", "node_modules/old")
                if new:
                    gitcall.git(repo, "add", "node_modules/new")
                (repo / "app.py").write_text("value = 2\n")

                with gitcall.leftover_commit(repo) as (head, index):
                    self.assertEqual(gitcall.git(repo, "ls-tree", "-r", "--name-only", head), "app.py")
                    self.assertEqual(gitcall.git(repo, "ls-files", env=index), "app.py")
                logs = []
                gitcall.commit_leftovers(repo, logs.append, set(), {"title": "fix api"})
                self.assertEqual(gitcall.git(repo, "rev-parse", "HEAD^{tree}"), gitcall.git(repo, "rev-parse", f"{head}^{{tree}}"), logs)
                self.assertEqual(gitcall.git(repo, "ls-files"), "app.py")
                self.assertEqual(any(f"unstaged {len(new)} " in line for line in logs), bool(new), logs)


if __name__ == "__main__":
    unittest.main()
