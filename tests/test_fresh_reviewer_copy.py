"""An interrupted file copy leaves no partial working file in a review checkout."""

from contextlib import suppress
import errno
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gitcall

SANDBOX = f"{gitcall.SANDBOX_PREFIX}fixture"


def tree(root, exact=True):
    """Each path below `root`: mode, user xattr, content or link target and a non-directory's
    mtime; `exact` adds every mtime, the inode and the link count."""
    state = {}
    for here, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(here, name)
            info, xattr = os.lstat(path), None
            with suppress(OSError):
                xattr = os.getxattr(path, "user.mime_type", follow_symlinks=False)
            kind = stat.S_IFMT(info.st_mode)
            state[str(path.relative_to(root))] = (
                info.st_mode, xattr, os.readlink(path) if kind == stat.S_IFLNK
                else path.read_bytes() if kind == stat.S_IFREG else None,
                *((info.st_mtime_ns, info.st_ino, info.st_nlink) if exact
                  else () if kind == stat.S_IFDIR else (info.st_mtime_ns,)))
    return state


def work(root, exact=False):
    """`tree` without git data or the root's test sandbox."""
    return {path: value for path, value in tree(root, exact).items()
            if path.split("/")[0] not in (".git", SANDBOX)}


class FreshReviewerCopy(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": ""}))
        self.round, self.logs = self.root / "round-1", []
        self.round.mkdir()

    def make_repo(self):
        repo = self.root / "acme"
        work_file, tool = repo / "work.txt", repo / "bin/tool.sh"
        tool.parent.mkdir(parents=True)
        work_file.write_text("ordinary work\n")
        tool.write_text("#!/bin/sh\necho ok\n")
        tool.chmod(0o755)
        for args in (("init", "-q", "-b", "ak/fix-api"), ("config", "user.name", "Fixture"),
                     ("config", "user.email", "fixture@localhost"), ("add", "."),
                     ("commit", "-q", "-m", "init")):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        for path, kind in ((work_file, b"text/plain"), (tool, b"text/x-shellscript")):
            with suppress(OSError):     # a file system without user xattrs copies none
                os.setxattr(path, "user.mime_type", kind)
        os.utime(tool, ns=(1_700_000_000_000_000_000,) * 2)
        (repo / "rel.link").symlink_to("../unrelated/target.txt")
        os.utime(repo / "rel.link", ns=(1_690_000_000_123_456_000,) * 2, follow_symlinks=False)
        (repo / "empty").mkdir()
        (repo / SANDBOX).mkdir()
        (repo / SANDBOX / "leftover.txt").write_text("skip me\n")
        (repo / ".git/source-only").write_text("source git\n")
        return repo

    def test_partial_copy_error_omits_incomplete_file_and_keeps_rest(self):
        repo = self.make_repo()
        (repo / "build").mkdir()
        artifact = repo / "build/flaky.o"
        artifact.write_bytes(b"transient object\n")
        before = work(repo, exact=True)
        expected = {path: value for path, value in work(repo).items() if path != "build/flaky.o"}
        self.assertEqual(expected["bin/tool.sh"][0] & 0o777, 0o755)
        self.assertEqual(expected["rel.link"][2], "../unrelated/target.txt")
        real_copyfile = shutil.copyfile

        for exc, warn in (
                (OSError(errno.ESTALE, os.strerror(errno.ESTALE), str(artifact)), True),
                (FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(artifact)), False)):
            with self.subTest(warn=warn):
                self.logs.clear()

                def partial_failure(src, dst, *args, **kwargs):
                    if Path(src) == artifact:
                        Path(dst).write_bytes(b"partial")
                        raise exc
                    return real_copyfile(src, dst, *args, **kwargs)

                with patch.object(shutil, "copyfile", partial_failure), \
                        gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                                  self.logs.append) as checkout:
                    self.assertEqual(checkout, self.round / "review-checkout")
                    self.assertFalse(os.path.lexists(checkout / "build/flaky.o"))
                    self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
                    self.assertEqual(work(checkout), expected)
                    self.assertTrue((checkout / ".git/HEAD").is_file())
                    self.assertFalse(os.path.lexists(checkout / ".git/source-only"))
                if warn:
                    self.assertTrue(any("WARN" in line and "flaky.o" in line
                                        for line in self.logs), self.logs)
                else:
                    self.assertEqual(self.logs, [])
                self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

    def test_same_round_retry_cleans_interrupted_checkout_without_following_links(self):
        repo = self.make_repo()
        before_repo, expected = work(repo, exact=True), work(repo)
        scratch = self.round / "scratch"
        scratch.mkdir()
        (scratch / "keep.txt").write_text("adjacent scratch\n")
        scratch.chmod(0o555)
        self.addCleanup(scratch.chmod, 0o755)
        out_dir = self.round / "reviewer"
        out_dir.mkdir()
        (out_dir / "final.md").write_text("prior output\n")
        before_scratch, before_out = tree(scratch), tree(out_dir)
        stale = self.round / "review-checkout"
        (stale / "stale/old").mkdir(parents=True)
        (stale / "stale/old/leftover.txt").write_text("stale\n")
        (stale / "repo-link").symlink_to(repo)
        (stale / "scratch-link").symlink_to(scratch)
        os.link(repo / "work.txt", stale / "hard.txt")

        with gitcall.reviewer_checkout(repo, out_dir, self.logs.append) as checkout:
            self.assertEqual(checkout, stale)
            for gone in ("stale", "repo-link", "scratch-link", "hard.txt"):
                self.assertFalse(os.path.lexists(checkout / gone))
            self.assertEqual(work(checkout), expected)
            self.assertEqual((scratch.stat().st_mode & 0o777, tree(scratch), tree(out_dir),
                              work(repo, exact=True)),
                             (0o555, before_scratch, before_out, before_repo))
        self.assertEqual((sorted(os.listdir(self.round)), self.logs, scratch.stat().st_mode & 0o777,
                          tree(scratch), tree(out_dir), work(repo, exact=True)),
                         (["reviewer", "scratch"], [], 0o555,
                          before_scratch, before_out, before_repo))

    def test_independent_reviews_use_distinct_round_directories(self):
        repo = self.make_repo()
        expected, before = work(repo), work(repo, exact=True)
        other_round = self.root / "round-2"
        other_round.mkdir()

        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as first:
            (first / "note.txt").write_text("round one edit\n")
            first_state = work(first, exact=True)
            with gitcall.reviewer_checkout(repo, other_round / "reviewer",
                                           self.logs.append) as second:
                self.assertEqual(second, other_round / "review-checkout")
                self.assertNotEqual(second, first)
                self.assertEqual((work(second), work(first, exact=True), work(repo, exact=True)),
                                 (expected, first_state, before))
            self.assertEqual((os.listdir(other_round), work(first, exact=True)), ([], first_state))
        self.assertEqual((os.listdir(self.round), work(repo, exact=True)),
                         (["reviewer-changes.patch"], before))


if __name__ == "__main__":
    unittest.main(verbosity=2)
