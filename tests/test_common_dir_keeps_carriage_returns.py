"""A repository whose path holds a carriage return is found where it is: a linked worktree
names its main checkout, a run's checkout is made and the repository locks, each through the
shared git directory read byte for byte, never as text folding the carriage return into a
newline."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, gitcall


class CarriageReturnInRepositoryPath(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "HOME", root / ".agentkit"))
        self.repo, self.linked = root / "acme\rwidgets", root / "linked"
        self.repo.mkdir()
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
        for args in (("init", "-q"),
                     ("-c", "user.name=Acme", "-c", "user.email=acme@example.test", "commit", "-q",
                      "--allow-empty", "-m", "initial"),
                     ("worktree", "add", "-q", "--detach", str(self.linked), "HEAD")):
            subprocess.run(["git", "-C", str(self.repo), *args], env=env, check=True,
                           capture_output=True)

    def test_a_linked_worktree_names_its_main_checkout(self):
        self.assertEqual(gitcall.main_checkout(self.linked), self.repo)

    def test_a_run_s_checkout_is_made(self):
        wt, _ = gitcall.make_worktree(self.repo, "20261209-1000-fix-api", "fix-api", "HEAD")
        self.assertTrue(wt.is_dir())

    def test_the_repository_locks_its_own_git_directory(self):
        with gitcall.repository_lock(self.repo) as (_, common):
            self.assertEqual(common, self.repo / ".git")


if __name__ == "__main__":
    unittest.main()
