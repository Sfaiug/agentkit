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
from agentkit import config, run


class ExactCheckout(unittest.TestCase):
    def test_siblings_from_root_and_subdirectory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            invalid = os.fsdecode(b"\xe9")
            for suffix in ("", " ", "\n", "\r", "\ufffd", invalid):
                repo = root / ("project" + suffix)
                subprocess.run(["git", "init", "-q", repo], check=True)
                nested = repo / "src"
                nested.mkdir()
                env = {"GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(repo)}
                for cwd, settings in ((repo, {}), (nested, {}), (root, env)):
                    with self.subTest(repo=repo, cwd=cwd), chdir(cwd), patch.dict(os.environ, settings):
                        if suffix == invalid:
                            with self.assertRaisesRegex(config.Error, "UTF-8") as error:
                                run.task_repo({}, root / "task.md")
                            str(error.exception).encode()  # preflight must be able to log the refusal
                        else:
                            self.assertEqual(run.task_repo({}, root / "task.md"), repo)


if __name__ == "__main__":
    unittest.main()
