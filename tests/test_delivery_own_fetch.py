"""A startup fetch updates only the checkout the run was given."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import run


class OwnFetch(LiveRuns):
    def setUp(self):
        super().setUp()
        self.clone = self.root / "clone"
        self.git(self.root, "clone", "-q", self.repo, self.clone)

    def test_a_missing_checkout_cannot_prune_its_parent(self):
        stale = "refs/remotes/origin/old"
        child = self.clone / "child"
        self.git(self.clone, "init", "-q", child)
        (child / ".git").rename(self.root / "moved.git")
        for inherited in ({}, {"GIT_DIR": str(self.clone / ".git")}):
            self.git(self.clone, "update-ref", stale, self.base)
            with self.subTest(env=inherited), patch.dict(os.environ, inherited):
                code, out = run.fetch_branches(child)
                self.assertEqual(self.git(self.clone, "rev-parse", "--verify", stale), self.base)
                self.assertNotEqual(code, 0, out)

    def test_fetch_uses_the_callers_url_rewrite(self):
        self.git(self.repo, "branch", "dev")
        gone = self.root / "gone.git"
        self.git(self.clone, "remote", "set-url", "origin", gone)
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": str(gone),
                                     "GIT_CONFIG_KEY_0": f"url.{self.repo}.insteadOf"}):
            code, out = run.fetch_branches(self.clone)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.git(self.clone, "rev-parse", "refs/remotes/origin/dev"), self.base)

    def test_custom_fetch_mapping_leaves_local_branches_tags_and_index_untouched(self):
        mapping = "+refs/heads/dev:refs/heads/dev"
        self.git(self.repo, "checkout", "-qb", "dev")
        self.git(self.repo, "commit", "--allow-empty", "-qm", "origin dev")
        tip = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "checkout", "-q", "main")
        for held in (False, True):
            with self.subTest(held=held):
                wt = self.root / f"custom-{int(held)}"
                self.git(self.root, "clone", "-q", self.repo, wt)
                self.git(wt, "config", "user.name", "Fixture")
                self.git(wt, "config", "user.email", "fixture@example.invalid")
                self.git(wt, "checkout", "-qb", "dev", self.base)
                self.git(wt, "commit", "--allow-empty", "-qm", "local dev")
                saved_dev = self.git(wt, "rev-parse", "dev")
                self.git(wt, "branch", "other", self.base)
                if not held:
                    self.git(wt, "checkout", "-q", "main")
                self.git(wt, "tag", "only-here", saved_dev)
                self.git(wt, "update-ref", "refs/remotes/origin/stale", self.base)
                self.git(wt, "update-ref", "refs/remotes/origin/dev", self.base)
                (wt / "other.py").write_text("staged\n")
                self.git(wt, "add", "other.py")
                staged = self.git(wt, "diff", "--cached")
                head_ref = self.git(wt, "symbolic-ref", "HEAD")
                self.git(wt, "config", "remote.origin.fetch", mapping)
                self.git(wt, "config", "remote.origin.pruneTags", "true")
                with patch.object(run, "fetch", wraps=run.fetch) as fetch:
                    code, out = run.fetch_branches(wt)
                self.assertEqual(code, 0, out)
                fetch.assert_called_once()
                self.assertEqual(self.git(wt, "rev-parse", "refs/remotes/origin/dev"), tip)
                self.assertEqual(self.git(wt, "rev-parse", "dev"), saved_dev)
                self.assertEqual(self.git(wt, "rev-parse", "other"), self.base)
                self.assertEqual(self.git(wt, "symbolic-ref", "HEAD"), head_ref)
                self.assertEqual(self.git(wt, "diff", "--cached"), staged)
                self.assertEqual(self.git(wt, "rev-parse", "--verify", "refs/tags/only-here"), saved_dev)
                self.assertNotEqual(run.git_out(wt, "show-ref", "--verify", "--quiet",
                                                "refs/remotes/origin/stale")[0], 0)
                self.assertEqual(self.git(wt, "config", "--get-all", "remote.origin.fetch"), mapping)


if __name__ == "__main__":
    unittest.main(verbosity=2)
