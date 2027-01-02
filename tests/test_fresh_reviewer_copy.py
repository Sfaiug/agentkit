"""An interrupted file copy leaves no partial working file in a review checkout."""

from contextlib import suppress
import errno
import json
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
from agentkit import config, gitcall, record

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

    def test_full_disk_aborts_review_and_a_retry_gets_the_whole_copy(self):
        repo = self.make_repo()
        before = work(repo, exact=True)
        out, tool = self.round / "reviewer", repo / "bin/tool.sh"
        copyfile = shutil.copyfile

        for code in (errno.ENOSPC, errno.EDQUOT):
            def partial(src, dst, *args, **kwargs):
                if Path(src) == tool:
                    Path(dst).write_bytes(b"partial")
                    raise OSError(code, os.strerror(code))
                return copyfile(src, dst, *args, **kwargs)

            with self.subTest(code=code), patch.object(shutil, "copyfile", partial):
                with self.assertRaises(config.Error) as raised:
                    with gitcall.reviewer_checkout(repo, out, self.logs.append, self.fail,
                                                   log_allocation=True):
                        self.fail("review started with an incomplete checkout")
                self.assertEqual(self.logs, [])
                self.assertEqual(raised.exception.__cause__.errno, code)
                self.assertIn(str(tool), str(raised.exception))
                self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

        with gitcall.reviewer_checkout(repo, out, self.logs.append) as checkout:
            self.assertEqual(work(checkout), work(repo))

    def test_review_respects_only_the_source_index_lock(self):
        repo = self.make_repo()
        owner = self.root / "owner"
        gitcall.git(self.root, "clone", "-q", str(repo), str(owner))
        out = self.round / "reviewer"
        lock = repo / ".git/index.lock"
        lock.write_bytes(b"in progress")
        with patch.dict(os.environ, GIT_INDEX_FILE=str(owner / ".git/index")):
            with self.assertRaisesRegex(config.Error, r"index\.lock"):
                with gitcall.reviewer_checkout(repo, out, self.logs.append):
                    self.fail("review started with a locked index")
            self.assertEqual(lock.read_bytes(), b"in progress")
            lock.rename(owner / ".git/index.lock")
            with gitcall.reviewer_checkout(repo, out, self.logs.append) as copy:
                self.assertEqual(work(copy), work(repo))

    def test_disposable_indexes_belong_to_the_reviewing_run(self):
        repo = self.make_repo()
        runs = self.root.resolve() / "runs"
        run = runs / "fix-api"
        git, indexes = gitcall.git, set()
        maker = {"pid": 42, "process_identity": {"boot": "boot", "ticks": 5}}
        self.enterContext(patch.object(record, "process_owner", return_value=maker))

        def watch(wt, command, *args, **kwargs):
            name = (kwargs.get("env") or {}).get("GIT_INDEX_FILE")
            if command == "write-tree" and name:
                folder = Path(name).parent
                self.assertEqual(folder.parent, run)
                self.assertEqual(json.loads((folder / record.SCRATCH).read_text()), maker)
                indexes.add(folder)
            return git(wt, command, *args, **kwargs)

        with patch.object(config, "RUNS", runs), patch.object(gitcall, "git", watch):
            out = run / "round-1" / "reviewer"
            with gitcall.reviewer_checkout(repo, out, self.logs.append) as copy:
                self.assertEqual(len(indexes), 2)
                self.assertEqual(sum(p.exists() for p in indexes), 1)
                self.assertFalse(any(copy.rglob(record.SCRATCH)))
            self.assertFalse(any(p.exists() for p in indexes))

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

    def test_a_reviewers_edits_are_what_its_copy_did_not_begin_with(self):
        repo = self.make_repo()
        gitcall.git(repo, "clone", "-q", ".", "inner")
        (repo / "inner/build.out").write_text("made by a suite\n")
        (repo / "work.txt").write_text("draft\n")
        settings = self.root / "gitconfig"      # git then takes what it once read for unchanged
        settings.write_text("[core]\n\tignoreStat = true\n")
        with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(settings)), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            self.assertEqual(gitcall.reviewer_edits(copy), [])      # no link, nested repository or its output
            (copy / ".git/info/exclude").write_text("*.log\n")
            (copy / "suite.log").write_text("made by a suite\n")
            gitcall.git(copy, "add", "-f", "suite.log")
            (copy / "inner/build.out").unlink()
            (copy / "bin/tool.sh").unlink()
            gitcall.git(copy, "restore", "bin/tool.sh")
            self.assertEqual(gitcall.reviewer_edits(copy), [])
            (copy / "rel.link").unlink()
            gitcall.git(copy, "update-index", "--skip-worktree", "work.txt")
            for name in ("work.txt", "note.txt"):
                (copy / name).write_text("round one edit\n")
            self.assertEqual(gitcall.reviewer_edits(copy), ["rel.link", "work.txt", "note.txt"])
            gitcall.git(copy, "add", "note.txt")
            gitcall.git(copy, "-c", "user.name=Reviewer", "-c", "user.email=reviewer@example.invalid",
                        "commit", "-qm", "Keep a draft")
            self.assertEqual(gitcall.reviewer_edits(copy), ["rel.link", "work.txt", "note.txt"])
            (copy / "work.txt").write_text("draft\n")
            (copy / "note.txt").unlink()
            (copy / "rel.link").symlink_to(os.readlink(repo / "rel.link"))
            self.assertEqual(gitcall.reviewer_edits(copy), [])

    def test_the_box_can_hide_the_repository_the_copy_borrows_from(self):
        repo = self.make_repo()
        (repo / ".gitattributes").write_text("*.bat text eol=crlf\n")
        (repo / "run.bat").write_bytes(b"echo one\n")
        os.utime(repo / "run.bat", (1_700_000_000,) * 2)
        gitcall.git(repo, "add", ".gitattributes", "run.bat")
        gitcall.git(repo, "commit", "-qm", "Add a script")
        with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append) as copy:
            script = copy / "run.bat"
            script.write_bytes(b"echo two\n")
            gitcall.git(copy, "restore", "run.bat")
            self.assertEqual(script.read_bytes(), b"echo one\r\n")
            hidden = repo.rename(self.root / "hidden")
            try:
                self.assertEqual(gitcall.reviewer_edits(copy), [])
                script.write_bytes(b"echo two\n")
                self.assertEqual(gitcall.reviewer_edits(copy), ["run.bat"])
                script.write_bytes(b"echo one\n")
                self.assertEqual(gitcall.reviewer_edits(copy), [])
            finally:
                hidden.rename(repo)

    def test_partial_cleanup_handles_transient_and_permanent_unlink_errors(self):
        repo = self.make_repo()
        (repo / "build").mkdir()
        artifact = repo / "build/flaky.o"
        artifact.write_bytes(b"transient object\n")
        before = work(repo, exact=True)
        partial = self.round / "review-checkout/build/flaky.o"
        real_copyfile, real_unlink = shutil.copyfile, os.unlink

        def partial_failure(src, dst, *args, **kwargs):
            if Path(src) == artifact:
                Path(dst).write_bytes(b"partial")
                raise OSError(errno.EIO, "copy I/O error", str(src))
            return real_copyfile(src, dst, *args, **kwargs)

        failures = [1]

        def flaky_unlink(path, *args, **kwargs):
            if Path(path) == partial and failures[0]:
                failures[0] -= 1
                raise OSError(errno.ESTALE, os.strerror(errno.ESTALE), str(path))
            return real_unlink(path, *args, **kwargs)

        with patch.object(shutil, "copyfile", partial_failure), \
                patch.object(os, "unlink", flaky_unlink), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                          self.logs.append) as checkout:
            self.assertFalse(os.path.lexists(checkout / "build/flaky.o"))
            self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
        self.assertTrue(any("WARN" in line and "copy I/O error" in line
                            for line in self.logs), self.logs)

        failures[0] = 2
        with patch.object(shutil, "copyfile", partial_failure), \
                patch.object(os, "unlink", flaky_unlink), \
                self.assertRaises(config.Error):
            with gitcall.reviewer_checkout(repo, self.round / "reviewer", self.logs.append):
                self.fail("partial checkout must not be yielded when unlink fails")
        self.assertEqual((os.listdir(self.round), work(repo, exact=True)), ([], before))

    def test_unlistable_directory_remains_present_for_relative_links(self):
        repo = self.make_repo()
        spool = repo / "spool"
        spool.mkdir(mode=0o300)
        self.addCleanup(spool.chmod, 0o700)
        (repo / "build-output").symlink_to("spool")
        real_scandir = os.scandir

        def deny_spool(path):
            if not isinstance(path, int) and Path(path) == spool:
                raise PermissionError(errno.EACCES, "permission denied", str(spool))
            return real_scandir(path)

        with patch.object(os, "scandir", deny_spool), \
                gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                          self.logs.append) as checkout:
            self.assertTrue((checkout / "spool").is_dir())
            self.assertEqual(os.readlink(checkout / "build-output"), "spool")
            (checkout / "build-output/result.txt").write_text("ok\n")
        self.assertTrue(any("WARN" in line and str(spool) in line for line in self.logs), self.logs)

    def test_overlong_destination_path_is_skipped_without_aborting_review(self):
        repo = self.make_repo()
        handoff = self.round / "review-checkout"
        limit = os.pathconf(self.root, "PC_PATH_MAX")
        depth = (limit - len(os.fsencode(handoff)) - 16) // 201
        nested = Path(*(["d" * 200] * depth))
        name_len = limit - len(os.fsencode(handoff / nested)) - 1
        artifact = nested / ("o" * (name_len - 2) + ".o")
        (repo / nested).mkdir(parents=True)
        (repo / artifact).write_bytes(b"overlong untracked build data")

        with gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                       self.logs.append) as checkout:
            self.assertEqual((checkout / "work.txt").read_text(), "ordinary work\n")
            self.assertTrue((checkout / nested).is_dir())
            self.assertEqual(os.listdir(checkout / nested), [])
        self.assertTrue(any("WARN skipped " in line and str(repo / artifact) in line
                            for line in self.logs), self.logs)

    def test_inherited_checkout_vars_keep_the_review_copy_isolated(self):
        repo = self.make_repo()
        head = gitcall.git(repo, "rev-parse", "HEAD")
        gitcall.git(repo, "update-ref", "refs/remotes/origin/main", head)
        gitcall.git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        (repo / ".git/info/exclude").write_text("*.ignored\n")
        (repo / "staged.txt").write_text("staged v1\n")
        gitcall.git(repo, "add", "staged.txt")
        (repo / "staged.txt").write_text("staged v2\n")
        (repo / "draft.txt").write_text("intent to add\n")
        gitcall.git(repo, "add", "-N", "draft.txt")
        (repo / "work.txt").write_text("unstaged edit\n")
        owner = self.root / "owner"
        gitcall.git(self.root, "clone", "-q", str(repo), str(owner))
        (owner / "owner.txt").write_text("owner staged\n")
        gitcall.git(owner, "add", "owner.txt")
        repo_cached = gitcall.git(repo, "diff", "--cached", "--raw", "--full-index", "-z",
                                  decode=bytes)
        before_repo = (work(repo, exact=True), head, (repo / ".git/index").read_bytes(),
                       gitcall.git(repo, "for-each-ref"))
        before_owner = (work(owner, exact=True), gitcall.git(owner, "remote"),
                        gitcall.git(owner, "rev-parse", "HEAD"),
                        (owner / ".git/index").read_bytes(), (owner / ".git/config").read_bytes(),
                        gitcall.git(owner, "for-each-ref"))
        cases = (
            {"GIT_DIR": str(owner / ".git"), "GIT_COMMON_DIR": str(owner / ".git"),
             "GIT_WORK_TREE": str(owner), "GIT_IMPLICIT_WORK_TREE": "1",
             "GIT_INDEX_FILE": str(owner / ".git/index"), "GIT_PREFIX": "sub/",
             "GIT_CONFIG": str(owner / ".git/config"),
             "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "user.name",
             "GIT_CONFIG_VALUE_0": "Caller Name"},
            {"GIT_DIR": str(owner / ".git")},
        )
        for env in cases:
            with self.subTest(keys=tuple(env)):
                patch_file = self.round / "reviewer-changes.patch"
                patch_file.unlink(missing_ok=True)
                with patch.dict(os.environ, env):
                    before_env = {k: os.environ[k] for k in env}
                    with gitcall.reviewer_checkout(repo, self.round / "reviewer",
                                                   self.logs.append, log_allocation=True) as copy:
                        ce = {**gitcall._worktree_env(copy), "GIT_CONFIG": None}
                        self.assertEqual(copy, self.round / "review-checkout")
                        self.assertEqual(gitcall.git(copy, "rev-parse", "HEAD", env=ce), head)
                        self.assertEqual(gitcall.git(copy, "diff", "--cached", "--raw",
                                                     "--full-index", "-z", env=ce, decode=bytes),
                                         repo_cached)
                        self.assertEqual(gitcall.git(copy, "symbolic-ref",
                                                     "refs/remotes/origin/HEAD", env=ce),
                                         "refs/remotes/origin/main")
                        self.assertEqual((copy / ".git/info/exclude").read_text(), "*.ignored\n")
                        if "GIT_CONFIG_COUNT" in env:
                            self.assertEqual(gitcall.git(copy, "config", "--get", "user.name",
                                                         env=ce), "Caller Name")
                        (copy / "review-note").write_text("private\n")
                        gitcall.git(copy, "add", "review-note", env=ce)
                    self.assertEqual({k: os.environ[k] for k in env}, before_env)
                self.assertIn("review-note", patch_file.read_text())
                self.assertEqual((work(repo, exact=True), gitcall.git(repo, "rev-parse", "HEAD"),
                                  (repo / ".git/index").read_bytes(),
                                  gitcall.git(repo, "for-each-ref")), before_repo)
                self.assertEqual((work(owner, exact=True), gitcall.git(owner, "remote"),
                                  gitcall.git(owner, "rev-parse", "HEAD"),
                                  (owner / ".git/index").read_bytes(),
                                  (owner / ".git/config").read_bytes(),
                                  gitcall.git(owner, "for-each-ref")), before_owner)
        plain, sub = self.root / "plain", repo / "plain-sub"
        plain.mkdir()
        sub.mkdir()
        for ws in (plain, sub):
            for wt_val in (owner, ws):
                with patch.dict(os.environ, GIT_DIR=str(owner / ".git"), GIT_WORK_TREE=str(wt_val),
                                GIT_INDEX_FILE=str(owner / ".git/index")):
                    with gitcall.reviewer_checkout(ws, self.round / "plain-out" / "reviewer",
                                                   self.logs.append, self.fail) as got:
                        self.assertEqual(got, ws.resolve())
                    self.assertFalse((self.round / "plain-out" / "review-checkout").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
