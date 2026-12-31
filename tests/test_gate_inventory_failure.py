"""A gate marks newly dirty paths as artifacts only from complete before/after Git reads."""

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
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ak-gate-inventory-"))).resolve()
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.enterContext(patch.object(config, name, self.root / name.lower()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            # Git can walk past a dangling .git link into a checkout containing TMPDIR.
            "GIT_CEILING_DIRECTORIES": str(self.root.parent),
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_RUN": "", "AGENTKIT_RUN_DIR": "",
            "AGENTKIT_SESSION": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": ""}))
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
            os.environ.pop(name, None)
        self.enterContext(patch.object(worker, "kill_marked"))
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
        return subprocess.run(["git", "-C", str(repo), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def checkout(self, name="fix-api"):
        directory, wt, branch = config.RUNS / name, config.WT / name, f"ak/{name}"
        directory.mkdir()
        self.git(self.repo, "worktree", "add", "-qb", branch, str(wt))
        state = {"run_id": name, "title": "Fix API", "state": "error", "verdict": None,
                 "repo": str(self.repo), "worktree": str(wt), "branch": branch,
                 "pid": os.getpid(), "finished_at": time.time(), "started_at": time.time() - 60,
                 "merged": False, "handed_back": True, "artifacts": ["earlier.out"]}
        record.save_state(directory, state)
        for path, text in (("keep.txt", "tracked draft\n"), ("work.txt", "untracked draft\n"),
                           ("earlier.out", "prior artifact\n")):
            (wt / path).write_text(text)
        return directory, wt, state

    def fail_on(self, stage, read_number, result=None):
        match, default = FAILURES[stage]
        real, reads, seen = gitcall.tool_run, [], []

        def tool_run(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            if "--no-renames" in cmd:
                reads.append(cmd)
            if len(reads) == read_number and match(cmd):
                return default if result is None else result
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
        cmd = "printf gen > build.out && mkdir -p out && printf nested > out/nested.txt"
        for read_number in (1, 2):
            for stage in FAILURES:
                with self.subTest(read=read_number, stage=stage):
                    directory, wt, state = self.checkout(f"fail-{read_number}-{stage}")
                    artifacts, log_path = {"earlier.out"}, directory / "donewhen.log"
                    with self.fail_on(stage, read_number)[0], self.assertRaises(config.Error) as raised:
                        gate.run_done_when([cmd], wt, log_path, artifacts)
                    self.assertNotIsInstance(raised.exception, gitcall.Stopped)
                    self.assertEqual(artifacts, {"earlier.out"})
                    self.assertEqual((wt / "build.out").exists(), read_number == 2)
                    if read_number == 1:
                        self.assertFalse(log_path.exists())
                    state["artifacts"] = sorted(artifacts)
                    self.assert_preserved_drafts(wt, state, excluded={"earlier.out"})

    def test_one_shot_inventory_failure_recovers_cleanly_on_retry(self):
        retry_cmd = "printf retry > retry.out && mkdir -p nested && printf ok > nested/out.txt"
        for read_number, stage in ((1, "tracked-exit"), (1, "untracked-warn"),
                                   (2, "tracked-warn"), (2, "untracked-exit")):
            with self.subTest(read=read_number, stage=stage):
                directory, wt, state = self.checkout(f"retry-{read_number}-{stage}")
                artifacts, log_path = {"earlier.out"}, directory / "donewhen.log"
                with self.fail_on(stage, read_number)[0], self.assertRaises(config.Error):
                    gate.run_done_when(["printf first > first.out"], wt, log_path, artifacts)
                self.assertEqual(artifacts, {"earlier.out"})
                ok, text = gate.run_done_when([retry_cmd], wt, log_path, artifacts)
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
                injected, seen = self.fail_on("untracked-exit", read_number, result=timeout)
                with injected, self.assertRaises(gitcall.Stopped):
                    gate.run_done_when(["printf ran >> runs.log"], wt, directory / "donewhen.log", artifacts)
                self.assertEqual(artifacts, {"earlier.out"})
                self.assertEqual([c for c in seen if c != "config"], ["diff", "ls-files"] * read_number)
                self.assertEqual((wt / "runs.log").read_text() if (wt / "runs.log").exists() else None,
                                 None if read_number == 1 else "ran")

    def test_normal_checkout_keeps_nested_artifacts_and_two_inventory_reads(self):
        directory, wt, state = self.checkout("normal")
        artifacts, real, seen = {"earlier.out"}, gitcall.tool_run, []

        def record_git(cmd, *args, **kwargs):
            seen.append(git_subcommand(cmd))
            return real(cmd, *args, **kwargs)

        cmd = ("printf out > build.out && mkdir -p dir/sub && printf deep > dir/sub/result.txt "
               "&& git init -q nested && printf inner > nested/a.txt")
        with patch.object(gitcall, "tool_run", record_git):
            ok, text = gate.run_done_when([cmd], wt, directory / "donewhen.log", artifacts)
        self.assertTrue(ok, text)
        self.assertEqual([c for c in seen if c != "config"], ["diff", "ls-files"] * 2)
        self.assertEqual(artifacts, {"earlier.out", "build.out", "dir/sub/result.txt", "nested/"})
        state["artifacts"] = sorted(artifacts)
        self.assert_preserved_drafts(wt, state, excluded=artifacts)

    def test_nested_artifact_over_draft(self):
        (self.repo / "report").mkdir()
        (self.repo / "report" / "old.txt").write_text("old\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "Report")
        commit = ("git -C sandbox add -A && git -C sandbox -c user.name=Fixture "
                  "-c user.email=fixture@localhost commit -qm Inner")
        cases = (   # label, file on disk before the gate, its labels then, command, labels it adds
            ("deep-draft-empty-repo", b"sandbox/deep/dr\xffaft.txt", set(), "git init -q sandbox", set()),
            ("nested-commit", b"sandbox/draft.txt", set(), f"git init -q sandbox && {commit}", set()),
            ("stale-label", b"sandbox/draft.txt", {"sandbox/"}, "git init -q sandbox", set()),
            ("marked-parent", b"sand\nbox/draft", {"./sand\nbox/"}, "git init -q 'sand\nbox'", set()),
            ("marked-child", b"sand\nbox/out", {"./sand\nbox/out"}, "git init -q 'sand\nbox'",
             {"./sand\nbox/out", "./sand\nbox/"}),
            ("ambiguous-child", b"sandbox/out\r", {"sandbox/out\n", "sandbox/out\r"},
             "git init -q sandbox", {"sandbox/out\n", "sandbox/out\r"}),
            ("prior-generated", b"sandbox/out.txt", {"sandbox/out.txt"}, "git init -q sandbox",
             {"sandbox/out.txt", "sandbox/"}),
            ("unrelated-output", b"sandbox/draft.txt", set(),
             "git init -q sandbox && git init -q sand && printf r > report && printf s > sandbox.txt",
             {"sand/", "report", "sandbox.txt"}),
        )
        for label, name, labels, cmd, added in cases:
            with self.subTest(label=label):
                directory, wt, _ = self.checkout(f"nested-{label}")
                (wt / "report" / "old.txt").unlink()
                (wt / "report").rmdir()
                (draft := wt / os.fsdecode(name)).parent.mkdir(parents=True)
                draft.write_text("draft\n")
                artifacts = {"earlier.out", *labels}
                ok, text = gate.run_done_when([cmd], wt, directory / "donewhen.log", artifacts)
                self.assertTrue(ok, text)
                self.assertEqual(artifacts, {"earlier.out", *added})

    def test_plain_and_ceiling_isolated_workspaces_skip_both_reads(self):
        # Let plain discovery reach / without seeing markers outside the fixture.
        del os.environ["GIT_CEILING_DIRECTORIES"]
        outer_markers = {parent / ".git" for parent in self.root.parents}
        lstat = os.lstat

        def fixture_lstat(path, **kwargs):
            if path in outer_markers:
                raise FileNotFoundError(path)
            return lstat(path, **kwargs)

        scratch, launcher, link = self.repo / "scratch", self.repo / "bin" / "check", self.repo / "check-link"
        launcher.parent.mkdir()
        launcher.write_text("#!/bin/sh\n")
        link.symlink_to(launcher)
        sym_ceiling = scratch
        for hop in range(33):
            (nxt := self.root / f"sym-{hop}").symlink_to(sym_ceiling)
            sym_ceiling = nxt
        cases = (
            ("plain", self.root / "plain", {}),
            ("ceiling", scratch / "ws", {"GIT_CEILING_DIRECTORIES": str(scratch)}),
            ("sym-ceiling", scratch / "ws-sym", {"GIT_CEILING_DIRECTORIES": str(sym_ceiling)}),
            ("file-dotdot", scratch / "ws-file", {"GIT_CEILING_DIRECTORIES": f"{launcher}/../../scratch"}),
            ("link-dotdot", scratch / "ws-link", {"GIT_CEILING_DIRECTORIES": f"{link}/../../scratch"}),
        )
        for label, cwd, extra_env in cases:
            cwd.mkdir(parents=True)
            with self.subTest(label=label):
                artifacts = {"earlier.out"}
                with patch.dict(os.environ, extra_env), patch.object(os, "lstat", fixture_lstat), \
                        patch.object(gitcall, "dirty_paths", side_effect=AssertionError("unexpected")):
                    ok, text = gate.run_done_when(
                        ["git init -q && printf hello > out.txt"], cwd, self.root / f"{label}.log", artifacts)
                self.assertTrue(ok, text)
                self.assertEqual(artifacts, {"earlier.out"})
                self.assertTrue((cwd / ".git").is_dir())
                self.assertEqual((cwd / "out.txt").read_text(), "hello")

    def test_broken_git_marker_and_explicit_git_dir_still_require_inventory(self):
        broken_file, broken_link, plain = self.root / "broken-file", self.root / "broken-link", self.root / "plain-env"
        sub, ws = broken_file / "sub", broken_file / "sub" / "ws"
        for directory in (ws, broken_link, plain):
            directory.mkdir(parents=True)
        (broken_file / ".git").write_text("gitdir: /nonexistent/repo\n")
        (broken_link / ".git").symlink_to(self.root / "missing-target")
        cases = (
            ("broken-file", broken_file, {}),
            ("broken-link", broken_link, {}),
            ("subdir-broken", ws, {}),
            ("self-ceiling", ws, {"GIT_CEILING_DIRECTORIES": str(ws)}),
            ("missing-dotdot-ceiling", ws, {"GIT_CEILING_DIRECTORIES": f"{broken_file}/missing/../sub"}),
            ("raw-dot-ceiling", ws, {"GIT_CEILING_DIRECTORIES": f":{sub}/."}),
            ("raw-slash-ceiling", ws, {"GIT_CEILING_DIRECTORIES": f":{broken_file}//sub"}),
            ("explicit-git-dir", plain, {"GIT_DIR": str(self.root / "missing-git-dir")}),
            ("empty-git-dir", plain, {"GIT_DIR": ""}),
        )
        for label, cwd, extra_env in cases:
            with self.subTest(label=label):
                artifacts, log_path = {"earlier.out"}, self.root / f"{label}.log"
                with patch.dict(os.environ, extra_env), self.assertRaises(config.Error):
                    gate.run_done_when(["printf ran > ran.txt"], cwd, log_path, artifacts)
                self.assertEqual(artifacts, {"earlier.out"})
                self.assertFalse((cwd / "ran.txt").exists())
                self.assertFalse(log_path.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
