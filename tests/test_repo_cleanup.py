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

from agentkit import config, gitcall, record, run, stop, worktrees  # noqa: E402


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
                 "stop_kept": True, "pid": os.getpid()}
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
                wt, run_dir, state = self.make_run(
                    name, f"---\ncleanup: {cmd}\n---\n# acme\n")
                before = (run_dir / "run.json").read_bytes()
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(stop.cmd_clean([name]), 0)
                self.assertFalse(wt.exists())
                self.git("show-ref", "--verify", "--quiet", f"refs/heads/{state['branch']}")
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

    def test_cleanup_waits_for_run_record_before_claiming_log(self):
        (config.ENV / "acme.env").write_text("RESOURCE=acme-job\n")
        for i, pr in enumerate((False, True)):
            with self.subTest(pr=pr):
                marker = self.root / f"release-{i}"
                wt, run_dir, state = self.make_run(
                    f"wait-record-{i}",
                    f'---\ncleanup: echo "${{RESOURCE:-wrong-job}}" >> {marker}\n---\n')
                if pr:
                    state["review_pr"] = "https://github.com/acme/widget/pull/7"
                    (run_dir / "run.json").write_text(json.dumps(state))
                with patch.object(worktrees.worker, "kill_marked"):
                    for bad, exc in ((None, record.Unreadable), ({**state, "repo": ""}, ValueError)):
                        with patch.object(record, "read_state", return_value=bad):
                            with self.assertRaises(exc):
                                worktrees.run_repo_cleanup(wt, run_dir)
                        self.assertFalse(marker.exists())
                        self.assertFalse((run_dir / "cleanup.log").exists())
                    worktrees.run_repo_cleanup(wt, run_dir)
                    worktrees.run_repo_cleanup(wt, run_dir)
                self.assertEqual(marker.read_text().splitlines(), ["acme-job"])

    def test_inaccessible_run_record_refuses_removal_until_readable(self):
        env_file = config.ENV / "acme.env"
        env_file.write_text("RESOURCE=acme-job\n")
        marker = self.root / "inaccessible-release"
        wt, run_dir, state = self.make_run(
            "inaccessible-record",
            f'---\ncleanup: echo "${{RESOURCE:-wrong-job}}" >> {marker}\n---\n')
        receipt, agents = run_dir / "run.json", wt / "AGENTS.md"
        saved = receipt.read_text()
        for path in (receipt, agents, env_file):
            self.addCleanup(lambda p=path: p.exists() and p.chmod(0o600))
        faults = [("corrupt", lambda: receipt.write_text("{"), lambda: receipt.write_text(saved)),
                  ("no-repo", lambda: receipt.write_text(json.dumps({**state, "repo": ""})),
                   lambda: receipt.write_text(saved))]
        if os.geteuid() != 0:
            for label, path in (("chmod-record", receipt), ("chmod-agents", agents),
                                ("chmod-env", env_file)):
                faults.append((label, lambda p=path: p.chmod(0o000), lambda p=path: p.chmod(0o600)))
        with patch.object(worktrees.worker, "kill_marked"):
            for name, break_it, restore in faults:
                with self.subTest(fault=name):
                    told = []
                    break_it()
                    try:
                        self.assertIsNone(worktrees.stop_checkout(state, told.append))
                    finally:
                        restore()
                    self.assertTrue(wt.exists())
                    self.assertFalse(marker.exists())
                    self.assertFalse((run_dir / "cleanup.log").exists())
                    self.assertTrue(any(f"left worktree {wt}" in line for line in told), told)
            self.assertTrue(worktrees.stop_checkout(state, lambda _: None))
        self.assertFalse(wt.exists())
        self.assertEqual(marker.read_text().splitlines(), ["acme-job"])

    def test_declared_only_raises_io_errors_when_strict(self):
        wt, _, _ = self.make_run("declared-strict", "---\ntests: echo ok\ncleanup: true\n---\n")
        read = Path.read_text

        def io_error(path, *args, **kw):
            if path == wt / "AGENTS.md":
                raise OSError(5, "Input/output error")
            return read(path, *args, **kw)

        with patch.object(Path, "read_text", io_error):
            self.assertIsNone(gitcall.declared(wt, "tests"))
            with self.assertRaises(OSError):
                gitcall.declared(wt, "cleanup", strict=True)

    def test_legacy_pr_cleanup_preserves_git_config_file_controls(self):
        settings = self.root / "acme.config"
        settings.write_text("[acme]\nprofile = isolated\n")
        (self.root / ".gitconfig").write_text("[acme]\nprofile = default\n")
        for key in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
            with self.subTest(key=key), patch.dict(
                    os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="0", **{key: str(settings)}):
                wt, run_dir, state = self.make_run(
                    f"legacy-{key.lower()}", f"---\ncleanup: git config --get acme.profile\n---\n{key}\n")
                state["review_pr"] = "https://github.com/acme/widget/pull/7"
                (run_dir / "run.json").write_text(json.dumps(state))
                with patch.object(worktrees.worker, "kill_marked"):
                    self.assertTrue(worktrees.stop_checkout(state, lambda _: None))
                self.assertEqual((run_dir / "cleanup.log").read_text().splitlines()[1:], ["isolated"])

    def test_new_pr_cleanup_uses_enclosing_caller_after_project_overlay(self):
        (config.ENV / "acme.env").write_text("GIT_CONFIG_VALUE_1=project\n")
        wt, run_dir, state = self.make_run(
            "pr-overlay", "---\ncleanup: git config --get acme.profile\n---\n")
        caller_env = dict(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="acme.profile",
                          GIT_CONFIG_VALUE_1="caller-secret")
        with patch.dict(os.environ, caller_env), gitcall.preserve_caller_controls() as caller:
            state.update(review_pr="https://github.com/acme/widget/pull/7",
                         **{gitcall.PR_GIT_FIELD: gitcall.controls_fingerprint(caller)})
            (run_dir / "run.json").write_text(json.dumps(state))
            gitcall.apply_pr_env(os.environ, caller, run._run_repo_env(self.repo))
            self.assertEqual(os.environ.get("GIT_CONFIG_VALUE_0"), "project")
            with patch.object(worktrees.worker, "kill_marked"):
                self.assertTrue(worktrees.stop_checkout(state, lambda _: None))
        self.assertEqual((run_dir / "cleanup.log").read_text().splitlines()[1:], ["project"])

        # Mismatched caller still refuses removal on a project env I/O fault, then skips once readable.
        wt2, run_dir2, state2 = self.make_run(
            "pr-mismatch", "---\ncleanup: git config --get acme.profile\n---\nmismatch\n")
        state2.update(review_pr="https://github.com/acme/widget/pull/7",
                      **{gitcall.PR_GIT_FIELD: gitcall.controls_fingerprint(caller_env)})
        (run_dir2 / "run.json").write_text(json.dumps(state2))
        env_file = config.ENV / "acme.env"
        env_file.unlink()
        env_file.symlink_to(self.root / "unmounted" / "acme.env")
        with patch.object(worktrees.worker, "kill_marked"):
            self.assertIsNone(worktrees.stop_checkout(state2, lambda _: None))
            self.assertTrue(wt2.exists())
            self.assertFalse((run_dir2 / "cleanup.log").exists())
            env_file.unlink()
            env_file.write_text("GIT_CONFIG_VALUE_1=project\n")
            self.assertTrue(worktrees.stop_checkout(state2, lambda _: None))
        self.assertFalse(wt2.exists())
        text = (run_dir2 / "cleanup.log").read_text()
        self.assertIn("could not run:", text)
        self.assertNotIn("caller-secret", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
