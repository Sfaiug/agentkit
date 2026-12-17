"""Worker boxes pass exact workspace Git directories through raw filesystem bytes."""

import functools
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]
from fixtures.sandbox import account_home  # noqa: E402
from agentkit import box, config  # noqa: E402


@functools.cache
def _can_box():
    try:
        box.check()
        return True
    except config.Error:
        return False


def _git_env(home):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(HOME=str(home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return env


def _bind_pairs(cmd):
    return {(cmd[i + 1], cmd[i + 2]) for i, arg in enumerate(cmd) if arg == "--bind"}


class DeliveryBoxPaths(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-box-paths-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        self.env = _git_env(self.root)

    def make_repo(self, name_bytes, *, worktree=None):
        repo = self.root / os.fsdecode(name_bytes)
        repo.mkdir()
        for args in (("init", "-q"),
                     ("-c", "user.name=Acme", "-c", "user.email=acme@example.test", "commit", "-q",
                      "--allow-empty", "-m", "initial")):
            subprocess.run(["git", "-C", str(repo), *args], env=self.env, check=True,
                           capture_output=True)
        if worktree is None:
            return repo, None
        wt = self.root / worktree
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt), "HEAD"],
                       env=self.env, check=True, capture_output=True)
        return repo, wt

    def assert_box_paths(self, ws, expected_git_dirs):
        expected = {ws.resolve(), *(path.resolve() for path in expected_git_dirs)}
        writable = box._writable(dict(self.env), ws, None, (), (), ())
        self.assertEqual(writable, expected)
        for path in expected:
            self.assertTrue(path.is_dir(), path)

        probe = (
            "import subprocess, sys\n"
            "from pathlib import Path\n"
            "for raw in sys.argv[1:]:\n"
            "    target = Path(raw)\n"
            "    assert target.is_dir(), raw\n"
            "    mark = target / '.ak-box-probe'\n"
            "    mark.write_text('ok')\n"
            "    mark.unlink()\n"
            "out = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'], "
            "capture_output=True, check=True).stdout\n"
            "assert out == b'true\\n', out\n"
            "print('ok')\n"
        )
        with patch.dict(os.environ, {"HOME": str(self.root)}), account_home(self.root), \
                box.command([sys.executable, "-c", probe, *(str(p) for p in sorted(expected))],
                            dict(self.env), self.out, cwd=ws) as (cmd, benv, spawn):
            binds = _bind_pairs(cmd)
            self.assertIn((str(ws.resolve()), str(ws.resolve())), binds)
            for git_dir in expected_git_dirs:
                real = git_dir.resolve()
                covered = ((str(real), str(real)) in binds
                           or any((str(parent), str(parent)) in binds for parent in real.parents
                                  if parent in expected))
                self.assertTrue(covered, (real, binds))
            if _can_box():
                result = subprocess.run(cmd, env=benv, cwd=ws, capture_output=True,
                                        timeout=60, pass_fds=spawn["pass_fds"])
                self.assertEqual((result.returncode, result.stdout), (0, b"ok\n"), result.stderr)
            elif os.environ.get("AGENTKIT_ACCEPTANCE_REQUIRED") == "1":
                self.fail("worker box is unsupported under AGENTKIT_ACCEPTANCE_REQUIRED=1")
        for path in expected:
            self.assertTrue(path.is_dir(), path)

    def test_linked_worktree_with_newline_in_repo_path(self):
        for name, wt_name in ((b"acme\n", "wt-end-lf"), (b"acme\nwidgets", "wt-mid-lf")):
            with self.subTest(name=name):
                repo, wt = self.make_repo(name, worktree=wt_name)
                common = repo / ".git"
                self.assert_box_paths(wt, {common, common / "worktrees" / wt_name})

    def test_ordinary_checkout(self):
        repo, _ = self.make_repo(b"ordinary")
        self.assert_box_paths(repo, {repo / ".git"})

    def test_carriage_returns_and_single_lf_trim(self):
        for name, wt_name in ((b"acme\r", "wt-end-cr"), (b"acme\rwidgets", "wt-mid-cr")):
            with self.subTest(name=name):
                repo, wt = self.make_repo(name, worktree=wt_name)
                common = repo / ".git"
                self.assert_box_paths(wt, {common, common / "worktrees" / wt_name})

        # A Git directory whose own name ends in LF or CR proves only Git's single trailing LF goes.
        for suffix in (b"\n", b"\r"):
            with self.subTest(trailing=suffix):
                ws = self.root / f"ws-{suffix[0]}"
                git_dir = self.root / os.fsdecode(b"gitdir" + suffix)
                ws.mkdir()
                subprocess.run(["git", "init", "-q", "--bare", str(git_dir)], env=self.env, check=True)
                subprocess.run(["git", "-C", str(git_dir), "config", "core.bare", "false"],
                               env=self.env, check=True)
                (ws / ".git").symlink_to(git_dir)
                self.assert_box_paths(ws, {git_dir})

    def test_utf8_repository(self):
        if os.environ.get("AK_EXPECT_ASCII") == "1":
            self.assertEqual(sys.getfilesystemencoding(), "ascii")
        repo, wt = self.make_repo("acme-\u00e9".encode("utf-8"), worktree="wt-utf8")
        common = repo / ".git"
        self.assert_box_paths(repo, {common})
        self.assert_box_paths(wt, {common, common / "worktrees/wt-utf8"})

    def test_git_env_and_error_handling_preserved(self):
        repo, wt = self.make_repo(b"acme\n", worktree="wt-env")
        common = repo / ".git"
        decoy = self.root / "decoy"
        decoy.mkdir()
        polluted = {**self.env, "GIT_DIR": str(decoy), "GIT_COMMON_DIR": str(decoy),
                    "GIT_WORK_TREE": str(decoy)}
        self.assertEqual(box._writable(polluted, wt, None, (), (), ()),
                         {wt.resolve(), common.resolve(), (common / "worktrees/wt-env").resolve()})

        broken = self.root / "broken"
        broken.mkdir()
        (broken / ".git").write_text("gitdir: /nonexistent-acme-path\n")
        with self.assertRaises(subprocess.CalledProcessError):
            box._writable(dict(self.env), broken, None, (), (), ())


class DeliveryBoxPathsCLocale(unittest.TestCase):
    def test_utf8_repository_under_c_locale(self):
        env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0",
               "AK_EXPECT_ASCII": "1"}
        child = subprocess.run([sys.executable, "-B", __file__,
                                "DeliveryBoxPaths.test_utf8_repository"],
                               env=env, capture_output=True, text=True)
        self.assertEqual(child.returncode, 0, child.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
