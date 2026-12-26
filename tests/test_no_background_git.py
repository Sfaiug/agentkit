"""Repository-local auto-gc suppression so Git never runs detached housekeeping under a turn.

Offline: real throwaway repositories under HOME and traced git children. No host process, seat,
service, global config or remote is read or changed.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
import subprocess
import threading
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gc, gitcall, watch


class NoBackgroundGit(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": str(self.root / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "acme", "GIT_AUTHOR_EMAIL": "acme@example.com",
            "GIT_COMMITTER_NAME": "acme", "GIT_COMMITTER_EMAIL": "acme@example.com"}))
        self.global_config = self.root / ".gitconfig"
        self.global_config.write_text("[gc]\n\tauto = 1\n[maintenance]\n\tauto = true\n")
        self.original = self.global_config.read_bytes()
        self.repo = self.repository(config.CODE / "acme")
        self.stack.enter_context(patch.object(watch, "gh_json", return_value=({}, "offline")))

    def git(self, repo, *args, **kw):
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                              text=True, **kw)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def repository(self, repo):
        repo.mkdir(parents=True)
        self.git(repo, "init", "-q", "-b", "main")
        self.git(repo, "commit", "--allow-empty", "-qm", "seed")
        return repo

    def worktree(self, name="fix-api", repo=None):
        tree, _ = gitcall.make_worktree(repo or self.repo, name, name, "main")
        return tree

    def test_a_runs_worktree_and_the_install_share_repository_settings(self):
        own = self.repository(self.root / "agentkit")
        for repo in (self.repo, own):
            tree = self.worktree(repo.name, repo)
            for checkout in (repo, tree):
                self.assertEqual(self.git(checkout, "config", "--local", "gc.auto"), "0")
                self.assertEqual(self.git(checkout, "config", "maintenance.auto"), "false")
        self.assertEqual(self.global_config.read_bytes(), self.original)

    def test_worktree_config_cannot_override_the_repository_housekeeping_policy(self):
        tree = self.worktree()
        self.git(self.repo, "config", "extensions.worktreeConfig", "true")
        for checkout in (self.repo, tree):
            self.git(checkout, "config", "--worktree", "gc.auto", "1")
            self.git(checkout, "config", "--worktree", "maintenance.auto", "true")
            gitcall.no_auto_gc(checkout)
            self.assertEqual(self.git(checkout, "config", "gc.auto"), "0")
            self.assertEqual(self.git(checkout, "config", "maintenance.auto"), "false")
        self.assertEqual(self.global_config.read_bytes(), self.original)

    def test_preparations_at_once_all_settle_the_policy_none_fails_on_another_ones_write(self):
        tree = self.worktree()
        self.git(self.repo, "config", "extensions.worktreeConfig", "true")
        for scope in ("--local", "--worktree"):
            with self.subTest(scope=scope):
                self.git(tree, "config", scope, "gc.auto", "1")
                self.git(tree, "config", scope, "maintenance.auto", "true")
                ready = threading.Barrier(8)

                def prepare(_):
                    ready.wait(timeout=10)
                    gitcall.no_auto_gc(tree)

                with ThreadPoolExecutor(8) as pool:
                    list(pool.map(prepare, range(8)))     # re-raises the first that failed
                self.assertEqual(self.git(tree, "config", "gc.auto"), "0")
                self.assertEqual(self.git(tree, "config", "maintenance.auto"), "false")

    def test_a_commit_above_the_auto_gc_threshold_starts_no_housekeeping_child(self):
        tree = self.worktree()
        # Git samples loose objects in bucket 17 for its auto-gc threshold.
        count, number = 0, 0
        while count < 4:
            data = f"loose object {number}".encode()
            number += 1
            if hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()[:2] == "17":
                self.git(tree, "hash-object", "-w", "--stdin", input=data.decode())
                count += 1
        trace = self.root / "commit.jsonl"
        self.git(tree, "commit", "--allow-empty", "-qm", "past threshold",
                 env={**os.environ, "GIT_TRACE2_EVENT": str(trace)})
        children = [row["argv"] for row in map(json.loads, trace.read_text().splitlines())
                    if row.get("event") == "child_start"]
        self.assertFalse(any(word in ("gc", "maintenance", "reflog")
                             for argv in children for word in argv), children)
        # The same objects really do trigger collection when the old setting is restored;
        # autoDetach=false keeps this control entirely in the foreground.
        control = self.root / "control.jsonl"
        self.git(tree, "-c", "gc.auto=1", "-c", "gc.autoDetach=false", "gc", "--auto",
                 env={**os.environ, "GIT_TRACE2_EVENT": str(control)})
        children = [row["argv"] for row in map(json.loads, control.read_text().splitlines())
                    if row.get("event") == "child_start"]
        self.assertTrue(any("repack" in argv for argv in children), children)

    def test_inherited_git_environment_cannot_configure_another_repository(self):
        other = self.repository(self.root / "other")
        with patch.dict(os.environ, {"GIT_DIR": str(other / ".git"),
                                     "GIT_WORK_TREE": str(other)}):
            gitcall.no_auto_gc(self.repo)
        self.assertEqual(self.git(other, "config", "gc.auto"), "1")
        self.assertEqual(self.git(self.repo, "config", "gc.auto"), "0")
        self.assertEqual(self.global_config.read_bytes(), self.original)

    def test_a_dry_tick_writes_no_config_and_packs_no_repository(self):
        with patch.object(gc, "pack_repositories",
                          side_effect=AssertionError("tick packed")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(watch.main(["--dry-run"]), 0)
        self.assertEqual(self.git(self.repo, "config", "gc.auto"), "1")


if __name__ == "__main__":
    unittest.main()
