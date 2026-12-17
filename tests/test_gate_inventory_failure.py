"""A gate marks newly dirty paths as artifacts only from complete before/after Git reads.

Real Git repositories and linked worktrees in local temporary storage, with one-shot Git
inventory failures, timeouts, plain workspaces, broken .git markers, and real branch saves.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, gitcall, record, worker, worktrees

DIAGNOSTIC = "fatal: index file corrupt"
WARNING = "warning: could not open directory 'drafts/': Permission denied\n"
FAILURES = {
    "tracked-exit": (lambda cmd: "--no-renames" in cmd, (128, "", DIAGNOSTIC)),
    "tracked-warn": (lambda cmd: "--no-renames" in cmd, (0, "", WARNING)),
    "untracked-exit": (lambda cmd: "--others" in cmd, (128, "", DIAGNOSTIC)),
    "untracked-warn": (lambda cmd: "--others" in cmd, (0, "", WARNING)),
}


def git_subcommand(cmd):
    index = 1
    while index < len(cmd) and cmd[index].startswith("-"):
        index += 2 if cmd[index] in ("-C", "-c") else 1
    return cmd[index] if index < len(cmd) else ""


class GateInventoryFailure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ak-gate-inventory-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_RUN": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_SESSION": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": ""}))
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_CEILING_DIRECTORIES"):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(worker, "kill_marked"))
        config.ensure_dirs()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.name", "Fixture")
        self.git(self.repo, "config", "user.email", "fixture@localhost")
        (self.repo / "keep.txt").write_text("base\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "Base")

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                capture_output=True, text=True)
        return result.stdout.strip()

    def checkout(self, name="fix-api"):
        directory, wt, branch = config.RUNS / name, config.WT / name, f"ak/{name}"
        directory.mkdir()
        self.git(self.repo, "worktree", "add", "-qb", branch, str(wt))
        state = {"run_id": name, "title": "Fix API", "state": "error", "verdict": None,
                 "repo": str(self.repo), "worktree": str(wt), "branch": branch,
                 "pid": os.getpid(), "finished_at": time.time(), "started_at": time.time() - 60,
                 "merged": False, "handed_back": True, "artifacts": ["earlier.out"]}
        record.save_state(directory, state)
        (wt / "keep.txt").write_text("tracked draft\n")
        (wt / "work.txt").write_text("untracked draft\n")
        (wt / "earlier.out").write_text("prior artifact\n")
        return directory, wt, state

    def fail_on(self, stage, read_number, result=None):
        match, default = FAILURES[stage]
        reply = default if result is None else result
        real, reads, seen = gitcall.tool_run, [], []

        def tool_run(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if "--no-renames" in cmd:
                reads.append(cmd)
            if len(reads) == read_number and match(cmd):
                return reply
            return real(cmd, *args, **kwargs)
        return patch.object(gitcall, "tool_run", tool_run), seen

    def assert_preserved_drafts(self, wt, state, excluded):
        lines = []
        self.assertTrue(worktrees.stop_checkout(state, lines.append, keep_branch=True), lines)
        self.assertFalse(wt.exists())
        branch = state["branch"]
        self.assertEqual(self.git(self.repo, "show", f"{branch}:keep.txt"), "tracked draft")
        self.assertEqual(self.git(self.repo, "show", f"{branch}:work.txt"), "untracked draft")
        saved = set(self.git(self.repo, "ls-tree", "-r", "--name-only", branch).splitlines())
        self.assertFalse(saved & set(excluded), saved)

    def test_failed_inventory_reads_preserve_artifacts_and_allow_branch_save(self):
        for read_number in (1, 2):
            for stage in FAILURES:
                with self.subTest(read=read_number, stage=stage):
                    directory, wt, state = self.checkout(f"fail-{read_number}-{stage}")
                    artifacts = {"earlier.out"}
                    log_path = directory / "donewhen.log"
                    cmd = "printf gen > build.out && mkdir -p out && printf nested > out/nested.txt"
                    injected, _ = self.fail_on(stage, read_number)
                    with injected, self.assertRaises(config.Error) as raised:
                        gate.run_done_when([cmd], wt, log_path, artifacts)
                    self.assertNotIsInstance(raised.exception, gitcall.Stopped)
                    self.assertEqual(artifacts, {"earlier.out"})
                    if read_number == 1:
                        self.assertFalse((wt / "build.out").exists())
                        self.assertFalse(log_path.exists())
                    else:
                        self.assertTrue((wt / "build.out").exists())
                    state["artifacts"] = sorted(artifacts)
                    self.assert_preserved_drafts(wt, state, excluded={"earlier.out"})

    def test_one_shot_inventory_failure_recovers_cleanly_on_retry(self):
        for read_number, stage in ((1, "tracked-exit"), (1, "untracked-warn"),
                                   (2, "tracked-warn"), (2, "untracked-exit")):
            with self.subTest(read=read_number, stage=stage):
                directory, wt, state = self.checkout(f"retry-{read_number}-{stage}")
                artifacts = {"earlier.out"}
                log_path = directory / "donewhen.log"
                injected, _ = self.fail_on(stage, read_number)
                with injected, self.assertRaises(config.Error):
                    gate.run_done_when(["printf first > first.out"], wt, log_path, artifacts)
                self.assertEqual(artifacts, {"earlier.out"})

                cmd = "printf retry > retry.out && mkdir -p nested && printf ok > nested/out.txt"
                ok, text = gate.run_done_when([cmd], wt, log_path, artifacts)
                self.assertTrue(ok, text)
                self.assertEqual(artifacts, {"earlier.out", "retry.out", "nested/out.txt"})
                state["artifacts"] = sorted(artifacts)
                self.assert_preserved_drafts(wt, state, excluded=artifacts)

    def test_inventory_timeout_preserves_stopped_without_retrying_gate(self):
        timeout = (None, "", "timed out after 120s")
        for read_number in (1, 2):
            with self.subTest(read=read_number):
                directory, wt, _ = self.checkout(f"timeout-{read_number}")
                artifacts = {"earlier.out"}
                log_path = directory / "donewhen.log"
                injected, seen = self.fail_on("untracked-exit", read_number, result=timeout)
                with injected, self.assertRaises(gitcall.Stopped):
                    gate.run_done_when(["printf ran >> runs.log"], wt, log_path, artifacts)
                self.assertEqual(artifacts, {"earlier.out"})
                if read_number == 1:
                    self.assertFalse((wt / "runs.log").exists())
                    self.assertEqual([c for c in seen if c != "config"], ["diff", "ls-files"])
                else:
                    self.assertEqual((wt / "runs.log").read_text(), "ran")
                    self.assertEqual([c for c in seen if c != "config"],
                                     ["diff", "ls-files", "diff", "ls-files"])

    def test_normal_checkout_keeps_nested_artifacts_and_two_inventory_reads(self):
        directory, wt, state = self.checkout("normal")
        artifacts = {"earlier.out"}
        real, seen = gitcall.tool_run, []

        def record_git(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            return real(cmd, *args, **kwargs)

        cmd = ("printf out > build.out && mkdir -p dir/sub && printf deep > dir/sub/result.txt "
               "&& git init -q nested && printf inner > nested/a.txt")
        with patch.object(gitcall, "tool_run", record_git):
            ok, text = gate.run_done_when([cmd], wt, directory / "donewhen.log", artifacts)
        self.assertTrue(ok, text)
        self.assertEqual([c for c in seen if c != "config"],
                         ["diff", "ls-files", "diff", "ls-files"])
        self.assertEqual(artifacts, {"earlier.out", "build.out", "dir/sub/result.txt", "nested/"})
        state["artifacts"] = sorted(artifacts)
        self.assert_preserved_drafts(wt, state, excluded=artifacts)

    def test_plain_and_ceiling_isolated_workspaces_skip_both_reads(self):
        plain = self.root / "plain"
        plain.mkdir()
        scratch = self.repo / "scratch"
        isolated, isolated_sym = scratch / "ws", scratch / "ws-sym"
        isolated.mkdir(parents=True)
        isolated_sym.mkdir(parents=True)
        sym_ceiling = self.root / "sym-scratch"
        sym_ceiling.symlink_to(scratch)
        cases = (
            ("plain", plain, {}),
            ("ceiling", isolated, {"GIT_CEILING_DIRECTORIES": str(scratch)}),
            ("sym-ceiling", isolated_sym, {"GIT_CEILING_DIRECTORIES": str(sym_ceiling)}),
        )
        for label, cwd, extra_env in cases:
            with self.subTest(label=label):
                artifacts = {"earlier.out"}
                with patch.dict(os.environ, extra_env), \
                        patch.object(gitcall, "dirty_paths", side_effect=AssertionError("unexpected")):
                    ok, text = gate.run_done_when(
                        ["git init -q && printf hello > out.txt"],
                        cwd, self.root / f"{label}.log", artifacts)
                self.assertTrue(ok, text)
                self.assertEqual(artifacts, {"earlier.out"})
                self.assertTrue((cwd / ".git").is_dir())
                self.assertEqual((cwd / "out.txt").read_text(), "hello")

    def test_broken_git_marker_and_explicit_git_dir_still_require_inventory(self):
        broken_file = self.root / "broken-file"
        broken_file.mkdir()
        (broken_file / ".git").write_text("gitdir: /nonexistent/repo\n")
        broken_link = self.root / "broken-link"
        broken_link.mkdir()
        (broken_link / ".git").symlink_to(self.root / "missing-target")
        nested_under_broken = broken_file / "sub"
        nested_under_broken.mkdir()
        plain = self.root / "plain-env"
        plain.mkdir()
        cases = (
            ("broken-file", broken_file, {}),
            ("broken-link", broken_link, {}),
            ("subdir-broken", nested_under_broken, {}),
            ("self-ceiling", nested_under_broken,
             {"GIT_CEILING_DIRECTORIES": str(nested_under_broken)}),
            ("explicit-git-dir", plain, {"GIT_DIR": str(self.root / "missing-git-dir")}),
            ("empty-git-dir", plain, {"GIT_DIR": ""}),
        )
        for label, cwd, extra_env in cases:
            with self.subTest(label=label):
                artifacts = {"earlier.out"}
                log_path = self.root / f"{label}.log"
                with patch.dict(os.environ, extra_env), self.assertRaises(config.Error):
                    gate.run_done_when(["printf ran > ran.txt"], cwd, log_path, artifacts)
                self.assertEqual(artifacts, {"earlier.out"})
                self.assertFalse((cwd / "ran.txt").exists())
                self.assertFalse(log_path.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
