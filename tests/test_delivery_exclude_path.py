"""A linked worktree excludes build junk in its checkout's shared file under the C locale."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]


class ExcludePath(unittest.TestCase):
    def test_linked_worktree_under_ascii(self):
        for encoding in ("ascii:surrogateescape", "utf-8"):
            with self.subTest(stdout=encoding):
                self.check_exclude(encoding)

    def check_exclude(self, encoding):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        repo = root / os.fsdecode("acme-\ufffd".encode())
        wt = root / "linked"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0", PYTHONIOENCODING=encoding)

        def git(cwd, *args):
            subprocess.run(["git", "-C", cwd, *args], env=env, check=True)

        git(root, "init", "-q", repo)
        git(repo, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
            "commit", "-qm", "initial", "--allow-empty")
        git(repo, "worktree", "add", "-q", "--detach", wt)
        exclude = repo / ".git/info/exclude"
        exclude.write_bytes(b"local.txt\n*.pyc")

        def prepare():
            subprocess.run([sys.executable, "-B", "-c", """
import sys
from pathlib import Path
from agentkit import gitcall
assert sys.getfilesystemencoding() == "ascii"
gitcall.exclude_junk(Path(sys.argv[1]), gitcall.logger(Path(sys.argv[2])))
""", wt, root], cwd=REPO, env=env, check=True, stdout=subprocess.PIPE)

        prepare()
        first = exclude.read_bytes()
        self.assertTrue(first.startswith(b"local.txt\n*.pyc\n"))
        self.assertEqual(first.splitlines().count(b"*.pyc"), 1)
        for name in ("local.txt", "__pycache__/item", "node_modules/item.js"):
            (wt / name).parent.mkdir(exist_ok=True)
            (wt / name).touch()
            git(wt, "check-ignore", "-q", name)
        prepare()
        self.assertEqual(exclude.read_bytes(), first)
        log = (root / "log.txt").read_bytes()
        self.assertEqual(log.count(b"excluded build junk in "), 1)
        self.assertIn(rb"acme-\xef\xbf\xbd/.git/info/exclude", log)
        self.assertIn(b"__pycache__/", log)


if __name__ == "__main__":
    unittest.main()
