"""A stopped Git operation belongs to one checkout even with another's GIT_DIR."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, gitcall, machine_turn
from fixtures.akbin import Home
from fixtures.gitrig import Rig


class PrivateGitState(unittest.TestCase):
    def test_only_the_conflicted_worktree_is_stopped_until_abort(self):
        home = self.enterContext(Home())
        self.enterContext(patch.dict(os.environ, home.env, clear=True))
        repo = Rig(home, files={"src/item": "base\n"})
        repo.branch("fix", {"src/item": "fix\n"}, push=False)
        repo.commit({"src/item": "main\n"}, push=False)
        linked = home.root / "linked"
        repo.git("worktree", "add", str(linked), "fix")
        alias = home.root / "alias"
        alias.symlink_to(linked / "src")
        nested = linked / "nested"
        repo.git("init", "-q", str(nested))
        (nested / ".git/HEAD").unlink()
        (nested / "src").mkdir()
        inherited = {"GIT_DIR": str(linked / ".git")}
        unreadable = {
            home.path: inherited,
            nested: inherited,
            nested / "src": inherited,
            linked / "src": {"GIT_CEILING_DIRECTORIES": str(linked)},
            linked: {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"},
        }
        for how in ("merge", "cherry-pick", "rebase"):
            with self.subTest(how=how):
                result = home.run("git", how, "main", cwd=linked)
                self.assertEqual(result.code, 1, result.err)
                self.assertTrue(gitcall.git(linked, "ls-files", "-u"))
                try:
                    with patch.dict(os.environ, GIT_DIR=str(repo.path / ".git")):
                        self.assertTrue(gitcall.in_progress(linked, how))
                        for workspace in (linked, linked / "src", alias / ".."):
                            with self.subTest(workspace=workspace):
                                self.assertTrue(machine_turn._stopped(workspace))
                    with patch.dict(os.environ, inherited):
                        self.assertFalse(machine_turn._stopped(repo.path))
                    for workspace, env in unreadable.items():
                        with self.subTest(unreadable=workspace), patch.dict(os.environ, env):
                            with self.assertRaises(config.Error):
                                gitcall.in_progress(workspace, how)
                            self.assertFalse(machine_turn._stopped(workspace))
                finally:
                    repo.git("-C", str(linked), how, "--abort")
                self.assertFalse(machine_turn._stopped(linked))


if __name__ == "__main__":
    unittest.main()
