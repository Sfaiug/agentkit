"""A strict suite key belongs to the requested checkout, even inside another repository."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import config, gitcall, update, versions


class StrictSuiteKey(LiveRuns):
    def test_inherited_git_directories_cannot_answer_for_another_checkout(self):
        other = self.root / "other" / self.repo.name
        linked = self.root / "linked"
        self.git(self.root, "clone", "-q", self.repo, other)
        self.git(other, "worktree", "add", "-q", "--detach", linked)
        first, second = map(gitcall.repository_ids, (self.repo, other))
        self.assertNotEqual(first, second)
        inherited = dict.fromkeys(("GIT_DIR", "GIT_COMMON_DIR"), str(self.repo / ".git"))
        call = gitcall.tool_run

        def timeout_probe(cmd, **kw):
            if "--local-env-vars" in cmd:
                return None, "", "timeout"
            return call(cmd, **kw)

        with patch.object(gitcall, "tool_run", timeout_probe), patch.dict(os.environ, inherited):
            for checkout in (other, linked):
                self.assertEqual(gitcall.repository_ids(checkout), first)
                self.assertEqual(gitcall.repository_ids(checkout, strict=True), second)

        self.git(self.repo, "config", "ak.repository", "a" * 12)
        self.git(other, "config", "ak.repository", "b" * 12)
        self.git(other, "config", "ak.suiteRepository", "c" * 12)
        with patch.dict(os.environ, inherited):
            self.assertEqual(gitcall.repository_ids(other), ("a" * 12, "a" * 12))
            self.assertEqual(gitcall.repository_ids(linked, strict=True), ("b" * 12, "c" * 12))

    def test_separate_git_directory_and_borrowed_clone_keep_both_keys(self):
        self.git(self.repo, "init", "-q", "--separate-git-dir", self.root / "acme.git")
        expected = gitcall.repository_ids(self.repo)
        self.assertNotEqual(*expected)
        clone = self.root / "check"
        gitcall.clone_borrowing(self.repo, clone, "--no-checkout")
        for checkout in (self.repo, clone):
            self.assertEqual(gitcall.repository_ids(checkout), expected)
            self.assertEqual(gitcall.repository_ids(checkout, strict=True), expected)

    def test_live_versions_key_on_the_install(self):
        install = update.agentkit_dir()
        self.git(self.root, "clone", "-q", self.repo, install)
        expected = gitcall.repository_ids(install)
        self.git(install, "init", "-q", "--separate-git-dir", versions.repository())
        linked = self.root / "version"
        self.git(install, "worktree", "add", "-q", "--detach", linked)
        self.assertEqual(gitcall.repository_ids(linked), expected)
        self.assertEqual(gitcall.repository_ids(linked, strict=True), expected)

    def test_no_git_after_a_nested_checkout_loses_its_git_directory(self):
        nested = self.repo / "nested"
        self.git(self.repo, "clone", "-q", self.repo, nested)
        (nested / ".git").rename(self.root / "parked")
        self.assertEqual(gitcall.repository_ids(nested), gitcall.repository_ids(self.repo))
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected Git call")):
            with self.assertRaises(config.Error):
                gitcall.repository_ids(nested, strict=True)
        (nested / ".git").write_text("gitdir: ../gone\n")
        with self.assertRaises(config.Error):
            gitcall.repository_ids(nested, strict=True)

    def test_an_explicit_key_cannot_rescue_a_broken_head(self):
        partial = self.root / "partial"
        self.git(self.root, "init", "-q", partial)
        self.git(partial, "remote", "add", "origin", self.repo)
        self.git(partial, "config", "remote.origin.promisor", "true")
        self.git(partial, "config", "ak.repository", "a" * 12)
        head = partial / ".git" / "HEAD"
        head.write_text(self.base + "\n")     # available only by fetching
        self.assertEqual(gitcall.repository_ids(partial), ("a" * 12, "a" * 12))
        with self.assertRaises(config.Error):
            gitcall.repository_ids(partial, strict=True)
        head.unlink()
        with self.assertRaises(config.Error):
            gitcall.repository_ids(partial, strict=True)

    def test_a_failed_read_never_substitutes_a_fallback_key(self):
        default = gitcall.repository_ids(self.repo)
        with patch.object(gitcall, "common_dir", side_effect=gitcall.Stopped("timeout")):
            self.assertEqual(gitcall.repository_ids(self.repo), default)
            with self.assertRaises(config.Error):
                gitcall.repository_ids(self.repo, strict=True)

        self.git(self.repo, "config", "ak.repository", "a" * 12)
        self.git(self.repo, "config", "ak.suiteRepository", "b" * 12)
        call = gitcall.tool_run

        def fail(cmd, **kw):
            return (code, "", "failed") if cmd[-1] == name else call(cmd, **kw)

        for name, code, fallback in (("ak.repository", 128, default),
                                     ("ak.suiteRepository", None, ("a" * 12, "a" * 12))):
            with self.subTest(name=name), patch.object(gitcall, "tool_run", fail):
                self.assertEqual(gitcall.repository_ids(self.repo), fallback)
                with self.assertRaises(config.Error):
                    gitcall.repository_ids(self.repo, strict=True)


if __name__ == "__main__":
    unittest.main()
