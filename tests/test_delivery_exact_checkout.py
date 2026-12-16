"""An implicit task stays in the launch checkout even when a sibling looks like it."""

from contextlib import chdir
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import run


class ExactCheckout(unittest.TestCase):
    def test_siblings_from_root_and_subdirectory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for suffix in ("", " ", "\n", "\r", "\ufffd", os.fsdecode(b"\xe9")):
                repo = root / ("project" + suffix)
                subprocess.run(["git", "init", "-q", repo], check=True)
                nested = repo / "src"
                nested.mkdir()
                for cwd in (repo, nested):
                    with self.subTest(cwd=cwd), chdir(cwd):
                        self.assertEqual(run.task_repo({}, root / "task.md"), repo)
                env = {"GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(repo)}
                with self.subTest(worktree=repo), chdir(root), patch.dict(os.environ, env):
                    self.assertEqual(run.task_repo({}, root / "task.md"), repo)


if __name__ == "__main__":
    unittest.main()
