"""An implicit task stays in the launch checkout even when a sibling looks like it."""

from contextlib import chdir, redirect_stdout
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
    def test_siblings(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(None):
            root = Path(tmp).resolve()
            log = run.logger(root)
            invalid = b"\xe9"
            for suffix in (b"", b" ", b"\n", b"\r", "\ufffd".encode(), invalid):
                repo = root / os.fsdecode(b"project" + suffix)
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
                            found = run.task_repo({}, root / "task.md")
                            self.assertEqual(found, repo)
                            log(f"repo: {found}")

    def test_siblings_in_ascii_locale(self):
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        subprocess.run([sys.executable, "-B", __file__, "ExactCheckout.test_siblings"], env=env, check=True)


if __name__ == "__main__":
    unittest.main()
