"""A repository's `cleanup:` line runs once in the checkout before any removal takes it."""

from contextlib import ExitStack, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from agentkit import config, run, stop, worktrees  # noqa: E402


class RepoCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="repo-cleanup-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            config.SESSION_ENV: "", config.RUN_DIR_ENV: "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for name in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(name, None)
        config.ensure_dirs()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Cleanup test")
        self.git("config", "user.email", "cleanup@localhost")
        (self.repo / "tracked").write_text("base\n")
        self.git("add", "tracked")
        self.git("commit", "-q", "-m", "base")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def make_run(self, name, agents):
        (self.repo / "AGENTS.md").write_text(agents)
        self.git("add", "AGENTS.md")
        self.git("commit", "-q", "-m", name)
        wt = config.WT / name
        branch = f"ak/{name}"
        self.git("worktree", "add", str(wt), "-b", branch)
        run_dir = config.RUNS / name
        run_dir.mkdir()
        state = {"run_id": name, "repo": str(self.repo), "worktree": str(wt),
                 "branch": branch, "state": "stopped", "verdict": "STOPPED",
                 "pid": os.getpid()}
        (run_dir / "run.json").write_text(json.dumps(state))
        (run_dir / "log.txt").write_text("")
        return wt, run_dir, state

    def cleanup_lines(self, run_dir):
        return [line for line in (run_dir / "log.txt").read_text().splitlines()
                if "repo cleanup:" in line]

    def test_declared_cleanup_runs_once_before_removal(self):
        counter = self.root / "counter"
        wt, run_dir, state = self.make_run(
            "cleanup-once",
            f"---\ncleanup: pwd && echo cleaned >> {counter}\n---\n# acme\n")
        worktrees.run_repo_cleanup(wt, run_dir)
        worktrees.run_repo_cleanup(wt, run_dir)
        self.assertTrue(worktrees.stop_checkout(state, lambda message: None))
        self.assertFalse(wt.exists())
        self.assertEqual(counter.read_text().splitlines(), ["cleaned"])
        self.assertIn(str(wt), (run_dir / "cleanup.log").read_text())
        [line] = self.cleanup_lines(run_dir)
        self.assertIn("exited 0", line)

    def test_cleanup_uses_its_own_checkout_when_git_variables_are_inherited(self):
        other = self.root / "other"
        self.git("clone", "-q", ".", other)
        self.git("branch", "cleanup-helper")
        self.git("-C", other, "branch", "cleanup-helper")
        wt, run_dir, _ = self.make_run(
            "cleanup-git",
            "---\ncleanup: git rev-parse --show-toplevel && git ls-files AGENTS.md && "
            'git -C "$OTHER" rev-parse --absolute-git-dir && git branch -q -D cleanup-helper\n---\n')
        with patch.dict(os.environ, {
                "OTHER": str(other), "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
                "GIT_INDEX_FILE": str(other / ".git" / "index")}):
            worktrees.run_repo_cleanup(wt, run_dir)

        self.assertEqual((run_dir / "cleanup.log").read_text().splitlines()[1:],
                         [str(wt), "AGENTS.md", str(other / ".git")])
        self.assertEqual(self.git("branch", "--list", "cleanup-helper"), "")
        self.assertEqual(self.git("-C", other, "branch", "--list", "cleanup-helper"), "cleanup-helper")

    def test_failing_cleanup_still_removes_and_keeps_result(self):
        for name, cmd in (("cleanup-fails", "exit 3"),
                          ("cleanup-missing", "ak-missing-cleanup-tool-99 --drop")):
            with self.subTest(cmd=cmd):
                wt, run_dir, _ = self.make_run(
                    name, f"---\ncleanup: {cmd}\n---\n# acme\n")
                before = (run_dir / "run.json").read_bytes()
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(stop.cmd_clean([name]), 0)
                self.assertFalse(wt.exists())
                self.assertEqual((run_dir / "run.json").read_bytes(), before)
                self.assertTrue((run_dir / "cleanup.log").exists())
                [line] = self.cleanup_lines(run_dir)
                self.assertNotIn("exited 0", line)

    def test_without_cleanup_nothing_runs(self):
        wt, run_dir, state = self.make_run(
            "no-cleanup", "---\nusers: none\n---\n# acme\n")
        self.assertTrue(worktrees.stop_checkout(state, lambda message: None))
        self.assertFalse(wt.exists())
        self.assertFalse((run_dir / "cleanup.log").exists())
        self.assertEqual(self.cleanup_lines(run_dir), [])
        self.assertEqual((run_dir / "log.txt").read_text(), "")

    def test_timed_out_cleanup_still_removes(self):
        wt, run_dir, state = self.make_run(
            "cleanup-slow", "---\ncleanup: sleep 30\n---\n# acme\n")
        with patch.object(worktrees, "CLEANUP_LIMIT", 1):
            self.assertTrue(worktrees.stop_checkout(state, lambda message: None))
        self.assertFalse(wt.exists())
        [line] = self.cleanup_lines(run_dir)
        self.assertIn("timed out", line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
