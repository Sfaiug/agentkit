"""Worker boxes pass exact workspace Git directories through raw filesystem bytes."""

import functools
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import DEFAULT, patch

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

    def test_one_failed_read_restarts_both_questions_with_a_ceiling(self):
        repo, wt = self.make_repo(b"acme-\xff", worktree="wt")
        common = repo / ".git"
        flags = ["--absolute-git-dir", "--git-common-dir"]
        filters = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE")
        env = {**self.env, **dict.fromkeys(filters, str(self.out))}
        for ws, own in ((repo, common), (wt, common / "worktrees/wt")):
            error = subprocess.CalledProcessError(128, "git", stderr=b"acme\nerror: \xff\n")
            for prefix in ([], [error], [DEFAULT, error]):
                with self.subTest(ws=ws, failed_at=len(prefix)):
                    with patch.object(subprocess, "run", wraps=subprocess.run,
                                      side_effect=prefix + [DEFAULT, DEFAULT]) as run:
                        self.assertEqual(box._writable(env, ws, None, (), (), ()), {ws, own, common})
                    self.assertEqual([call.args[0][1:] for call in run.call_args_list],
                                     [["rev-parse", flag] for flag in flags[:len(prefix)] + flags])
                    for i, call in enumerate(run.call_args_list):
                        options = call.kwargs
                        self.assertEqual(options["cwd"], ws)
                        self.assertTrue(options["check"] and options["capture_output"])
                        self.assertEqual((options["text"], options["timeout"]), (False, 10))
                        clean = options["env"]
                        self.assertTrue(clean.keys().isdisjoint(filters))
                        self.assertEqual((clean["GIT_TERMINAL_PROMPT"], clean["GH_PROMPT_DISABLED"]),
                                         ("0", "1"))
                        self.assertEqual(clean.get("GIT_CEILING_DIRECTORIES"),
                                         str(ws.parent) if prefix and i >= len(prefix) else None)

    def assert_refused(self, ws, *replies, change=None):
        original = next(reply for reply in replies if isinstance(reply, Exception))
        git = box._git

        def read(*args, **kwargs):
            reply = replies[calls.call_count - 1]
            try:
                if isinstance(reply, Exception):
                    raise reply
                if reply is DEFAULT:
                    return git(*args, **kwargs)
                return subprocess.CompletedProcess("git", 0, reply)
            finally:
                if change and calls.call_count == len(replies):
                    change()

        with patch.object(box, "_git", side_effect=read) as calls, \
                self.assertRaises(type(original)) as caught:
            box._writable(self.env, ws, None, (), (), ())
        self.assertIs(caught.exception, original)
        self.assertEqual(calls.call_count, len(replies))

    def test_wrong_answers_and_second_errors_keep_the_original_failure(self):
        repo, wt = self.make_repo(b"acme", worktree="wt")
        common = os.fsencode(repo / ".git") + b"\n"
        own = os.fsencode(repo / ".git/worktrees/wt") + b"\n"
        failure = subprocess.CalledProcessError(128, "git")
        for wrong in (b"", b".git\n", own[:-1], common, own + b"\0\n"):
            with self.subTest(wrong=wrong):
                self.assert_refused(wt, failure, wrong, DEFAULT)
        self.assert_refused(wt, common, failure)
        self.assert_refused(wt, DEFAULT, failure, common, own)
        self.assert_refused(wt, failure, DEFAULT, own)
        self.assert_refused(repo, failure, DEFAULT, b".git/../.git\n")
        for error in (subprocess.CalledProcessError(1, "git"), subprocess.TimeoutExpired("git", 10),
                      OSError("git")):
            self.assert_refused(repo, error)
            self.assert_refused(repo, failure, DEFAULT, error)
        self.assert_refused(repo, failure, subprocess.CalledProcessError(128, "git"))

    def test_replacement_at_either_comparison_refuses_recovery(self):
        repo, wt = self.make_repo(b"acme", worktree="wt")
        own = repo / ".git/worktrees/wt"
        failure = subprocess.CalledProcessError(128, "git")
        alias = self.root / "current"
        alias.symlink_to(wt)
        (self.root / "next").symlink_to(repo)
        self.assert_refused(alias, failure, change=lambda: (self.root / "next").replace(alias))
        for path in (wt / ".git", own / "gitdir", own / "commondir"):
            def replace():
                data = path.read_bytes()
                path.unlink()
                path.write_bytes(data)

            with self.subTest(path=path):
                self.assert_refused(wt, failure, change=replace)
                self.assert_refused(wt, DEFAULT, failure, DEFAULT, DEFAULT, change=replace)
        self.assert_refused(wt, failure, change=lambda: (own / "gitdir").write_bytes(b"elsewhere\n"))

        def move():
            saved = repo.rename(self.root / "saved")
            repo.mkdir()
            (saved / ".git").rename(repo / ".git")

        self.assert_refused(repo, failure, DEFAULT, DEFAULT, change=move)

    def test_uncertain_layout_only_disables_recovery(self):
        repo, wt = self.make_repo(b"acme", worktree="wt")
        common = repo / ".git"
        own = common / "worktrees/wt"
        failure = subprocess.CalledProcessError(128, "git")
        back = own / "gitdir"
        back.write_bytes(os.fsencode(wt / ".git") + b"\nextra\n")
        self.assert_refused(wt, failure)
        back.unlink()
        os.mkfifo(back)
        self.assert_refused(wt, failure)
        self.assertEqual(box._writable(self.env, wt, None, (), (), ()), {wt, own, common})
        storage = common.rename(self.root / "storage")
        common.symlink_to(storage)
        self.assert_refused(repo, failure)
        self.assertEqual(box._writable(self.env, repo, None, (), (), ()), {repo, storage})
        (self.root / "parent:acme").mkdir()
        ambiguous, _ = self.make_repo(b"parent:acme/repo")
        self.assert_refused(ambiguous, failure)
        self.assertEqual(box._writable(self.env, ambiguous, None, (), (), ()),
                         {ambiguous, ambiguous / ".git"})

    def test_a_turn_s_hooks_and_its_prune_of_checkouts_go_with_its_box(self):
        if not _can_box() and os.environ.get("AGENTKIT_ACCEPTANCE_REQUIRED") != "1":
            self.skipTest("worker box is unsupported")
        git = lambda cwd, *args: subprocess.check_output(["git", "-C", cwd, *args], env=self.env, text=True)
        repo, wt = self.make_repo(b"acme", worktree="own")
        far, mark, tip = self.root / "far", self.root / "ran", git(wt, "rev-parse", "HEAD")
        git(repo, "worktree", "add", "-q", "--detach", far / "other")
        (repo / ".git/commondir").write_text(".\n")     # an earlier turn's: still everyone's storage
        (wt / "run.sh").write_text(f"#!/bin/sh\ntouch '{mark}' || :\n")
        (wt / "run.sh").chmod(0o755)
        turn = """for hook in post-index-change post-checkout; do cp run.sh "$COMMON/hooks/$hook"; done
            ln -sf run.sh "$COMMON/info/exclude"
            git worktree prune; git worktree add -q --detach /tmp/base; git -C /tmp/base rev-parse HEAD
            echo new >new; git add new; git -c user.name=Acme -c user.email=acme@example.test commit -qm new"""
        with patch.dict(os.environ, {"HOME": str(self.root)}), account_home(self.root), \
                box.command(["bash", "-ec", turn], {**self.env, "COMMON": str(repo / ".git")},
                            self.out, cwd=wt, hidden=[far]) as (cmd, env, spawn):
            said = subprocess.check_output(cmd, env=env, cwd=wt, text=True, pass_fds=spawn["pass_fds"])
        self.assertEqual((said, git(wt, "log", "-1", "--format=%s %P")), (tip, f"new {tip}"))
        for checkout in (repo, wt, far / "other"):
            git(checkout, "status")
        git(repo, "worktree", "add", "-q", "--detach", self.root / "next")
        self.assertFalse(mark.exists() or (repo / ".git/info/exclude").is_symlink())
        self.assertEqual(git(repo, "worktree", "list").count("\n"), 4)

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
