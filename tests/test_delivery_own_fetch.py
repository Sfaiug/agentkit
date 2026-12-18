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


if __name__ == "__main__":
    unittest.main(verbosity=2)
