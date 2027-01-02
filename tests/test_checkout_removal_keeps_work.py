"""Every removal keeping a run's branch saves its work there, or leaves the checkout.

Real Git repositories; workers, GitHub, seats and process readings are fixtures.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, deliver, gc, gitcall, orch, record, roundloop, run, turns, worktrees
from agentkit.harness import muse, opencode
from fixtures.own_pr import OwnPr
from fixtures.sandbox import private_sweep

DAY = 86400


class CheckoutRemoval(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-checkout-removal-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE", "JOBS"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "",
            "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0", "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}))
        for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
                     "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG",
                     "CLAUDE_CONFIG_DIR", "CODEX_HOME", "GROK_HOME", config.ADAPTER_DIR_ENV):
            os.environ.pop(name, None)
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        self.stack.enter_context(patch.object(gc, "disk_pressure", return_value=False))
        self.stack.enter_context(patch.object(gc.retention, "process_paths", return_value=set()))
        self.stack.enter_context(patch.object(gc.retention, "writer_active", return_value=False))
        self.stack.enter_context(patch("agentkit.browser.close_owned"))
        config.ensure_dirs()
        private_sweep(self)
        self.cfg = config.load()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.name", "Fixture")
        self.git(self.repo, "config", "user.email", "fixture@localhost")
        (self.repo / "tracked.txt").write_text("base\n")
        (self.repo / "deleted.txt").write_text("delete me\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "Base")

    def git(self, repo, *args, check=True):
        result = subprocess.run(["git", "-C", str(repo), *args], check=check,
                                capture_output=True, text=True)
        return result.stdout.strip() if check else result

    def checkout(self, name="fix-api", **extra):
        directory, wt, branch = config.RUNS / name, config.WT / name, f"ak/{name}"
        directory.mkdir()
        self.git(self.repo, "worktree", "add", "-qb", branch, str(wt))
        head = self.git(wt, "rev-parse", "HEAD")
        state = {"run_id": name, "title": "Fix API", "state": "blocked", "verdict": "BLOCKED",
                 "repo": str(self.repo), "worktree": str(wt), "branch": branch,
                 "pid": os.getpid(), "finished_at": time.time() - 60, "started_at": time.time() - 120,
                 "merged": False, "handed_back": True, "rounds": 3, "round_summaries": [],
                 "base": "main", "base_sha": head, "executor": "opus", "reviewer": "astra",
                 "findings": "", "artifacts": ["generated.txt"], **extra}
        record.save_state(directory, state)
        (directory / "task.md").write_text("# Fix API\n\n## Done when\n```bash\ntrue\n```\n")
        (directory / "log.txt").touch()
        return directory, wt, state

    def edit(self, wt):
        (wt / "tracked.txt").write_text("fixed\n")
        (wt / "deleted.txt").unlink()
        (wt / "new file.txt").write_text("new work\n")
        (wt / "staged.txt").write_text("staged work\n")
        (wt / "generated.txt").write_text("done-when output\n")
        (wt / ".ak-test-leftover").mkdir()
        (wt / ".ak-test-leftover" / "junk").write_text("sandbox\n")
        (wt / "venv").symlink_to(self.root)
        (wt / ".gitignore").write_text("ignored.txt\n")
        (wt / "ignored.txt").write_text("ignored\n")
        self.git(wt, "add", "staged.txt", "generated.txt", "venv")

    def assert_saved(self, wt, state):
        self.assertFalse(wt.exists())
        branch = state["branch"]
        self.assertEqual(self.git(self.repo, "show", f"{branch}:tracked.txt"), "fixed")
        self.assertEqual(self.git(self.repo, "show", f"{branch}:new file.txt"), "new work")
        self.assertEqual(self.git(self.repo, "show", f"{branch}:staged.txt"), "staged work")
        self.assertEqual(self.git(self.repo, "ls-tree", "--name-only", branch).splitlines(),
                         [".gitignore", "new file.txt", "staged.txt", "tracked.txt"])

    def test_blocked_task_fixer_saves_work_at_handback(self):
        directory, wt, state = self.checkout(state="running", verdict=None,
                                             round_summaries=[{"round": 1, "verdict": "FAIL",
                                                               "done_when": True, "summary": "Fix the API"}])

        def fixer(lp, role, _text, _name):
            self.assertEqual(role, "fixer")
            self.edit(lp.wt)
            raise turns.Blocked("Task needs a decision", "## Blocked\n\nTask needs a decision")

        opts = {"--exec": None, "--review": None, "--rounds": None, "--no-worktree": False}
        with patch.object(run, "collect_usage", return_value={}), \
                patch.object(run, "ready_order", return_value=["opus", "astra"]), \
                patch.object(run, "pick_models", return_value=("opus", "astra")), \
                patch.object(roundloop, "execute", side_effect=fixer):
            ended = run.loop(self.cfg, directory, directory / "task.md", opts,
                             lambda _: None, prior=state)
        self.assertEqual(ended["state"], "blocked")
        ended["handed_back"] = True
        record.save_state(directory, ended)
        worktrees.settle_run(ended, directory)
        self.assert_saved(wt, state)

    def test_blocked_delivery_retry_saves_work(self):
        directory, wt, state = self.checkout(state="pass", verdict="PASS", merge_failed=True)

        def fixer(lp):
            self.edit(lp.wt)
            raise turns.Blocked("Cannot deliver this task", "## Blocked\n\nCannot deliver this task")

        def finish(state, directory, log, cfg):
            state["handed_back"] = True
            record.save_state(directory, state)
            worktrees.settle_run(state, directory, log)
            return 1

        with patch.object(run.box, "check"), patch.object(run, "review_pass", return_value=True), \
                patch.object(run, "require_review_pass"), \
                patch.object(run, "merge", side_effect=fixer), patch.object(run, "finish", side_effect=finish), \
                patch.object(run.history, "Sampler"), patch.object(run, "stop_run_tree"), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(run.cmd_merge([directory.name]), 1)
        self.assertEqual(record.read_state(directory)["state"], "blocked")
        self.assert_saved(wt, state)

    def test_collection_roots_are_private(self):
        case = CheckoutRemoval()        # one whose sweep would leave its own root never starts
        case.root = self.root / "case"
        case.root.mkdir()
        (case.root / "system-tmp").symlink_to(self.repo)
        with ExitStack() as case.stack, self.assertRaises(AssertionError):
            private_sweep(case)

        root = self.root.resolve()
        for base in (gc.TMP_BASE, gc.VAR_TMP_BASE):
            self.assertIsInstance(base, Path)
            self.assertFalse(base.is_symlink())
            self.assertTrue(base.is_dir())
            resolved = base.resolve()
            self.assertTrue(resolved.is_relative_to(root))
            self.assertNotEqual(resolved, root)

        unrelated = tempfile.TemporaryDirectory(prefix=".ak-test-sentinel-", dir=REPO)
        self.addCleanup(unrelated.cleanup)
        outside = Path(unrelated.name)
        with patch.dict(os.environ, XDG_DATA_HOME=str(outside), OPENCODE_DB=str(outside / "acme.db")):
            private_sweep(self)
            for path in (muse.sessions(), opencode.database()):
                self.assertTrue(path.resolve().is_relative_to(root), path)

        sentinel = outside / "smoke-sentinel"
        sentinel.mkdir()
        (sentinel / "keep.txt").write_text("keep\n")
        (config.ENV / "acme.env").write_text(f"TMPDIR={outside}\n")

        private_entry = gc.TMP_BASE / "expired-entry"
        private_entry.mkdir()
        (private_entry / "stale.txt").write_text("stale\n")

        self.assertIsNone(gc.repo_tmp_base(str(outside)))
        self.assertIsNone(gc.repo_tmp_base("/var/tmp/unrelated-sentinel"))

        future = time.time() + gc.TMP_AGE + 60
        with patch.object(gc.retention, "process_dirs", return_value=[]), \
                patch.object(gc.time, "time", return_value=future):
            removed = gc.gc(lambda _: None)

        self.assertIn(str(private_entry), removed)
        self.assertFalse(private_entry.exists())
        self.assertNotIn(str(sentinel), removed)
        self.assertTrue((sentinel / "keep.txt").is_file())

    def test_collector_after_handback_saves_work(self):
        directory, wt, state = self.checkout()
        self.edit(wt)
        self.assertIn(str(wt), gc.gc(lambda _: None))
        self.assertTrue(directory.exists())
        self.assert_saved(wt, state)

    def test_staged_rename_saves_both_sides(self):
        directory, wt, state = self.checkout()
        self.git(wt, "mv", "tracked.txt", "renamed.txt")
        removed = worktrees.stop_checkout(state, lambda _: None, keep_branch=True)
        self.assertEqual(self.git(self.repo, "ls-tree", "--name-only", state["branch"]).splitlines(),
                         ["deleted.txt", "renamed.txt"])
        self.assertEqual(self.git(self.repo, "show", f"{state['branch']}:renamed.txt"), "base")
        self.assertTrue(removed)
        self.assertFalse(wt.exists())
        self.assertFalse(record.read_state(directory).get("checkout_kept"))

    def test_new_ignore_rule_keeps_staged_deletions_and_moves(self):
        _, wt, state = self.checkout()
        self.git(wt, "rm", "deleted.txt")
        self.git(wt, "mv", "tracked.txt", "notes.md")
        (wt / ".gitignore").write_text("*.txt\n")
        self.git(wt, "add", ".gitignore")
        (wt / "ignored.txt").write_text("generated\n")
        expected = self.git(wt, "write-tree")
        self.assertTrue(worktrees.drop_checkout(state, self.fail, keep_branch=True))
        self.assertFalse(wt.exists())
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"] + "^{tree}"), expected)

    def test_a_name_opening_in_whitespace_is_work_not_junk(self):
        # ` venv` comes first in both listings, where trimming would leave the junk `venv`
        for name in ("tracked", "untracked"):
            with self.subTest(name):
                _, wt, state = self.checkout(name)
                if name == "tracked":
                    (wt / " venv").write_text("base\n")
                    self.git(wt, "add", "--", " venv")
                    self.git(wt, "commit", "-qm", "Track the draft")
                (wt / " venv").write_text("unfinished work\n")
                self.assertTrue(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
                self.assertEqual(self.git(self.repo, "show", f"{state['branch']}: venv"),
                                 "unfinished work")

    def test_dependency_ending_uses_the_same_removal(self):
        directory, wt, state = self.checkout()
        self.edit(wt)
        deliver.end_on_dependency(self.cfg, directory, state, lambda _: None, "Dependency failed")
        self.assert_saved(wt, state)

    def test_hooks_cannot_rewrite_or_refuse_the_preservation_commit(self):
        for name, body in (("rewrite", "echo rewritten > tracked.txt\ngit add tracked.txt"),
                           ("refuse", "exit 1")):
            with self.subTest(hook=name):
                directory, wt, state = self.checkout(name)
                self.edit(wt)
                hooks = self.root / "hooks"
                hooks.mkdir(exist_ok=True)
                hook = hooks / "pre-commit"
                hook.write_text(f"#!/bin/sh\necho called > '{directory / 'hook-called'}'\n{body}\n")
                hook.chmod(0o755)
                self.git(self.repo, "config", "core.hooksPath", str(hooks))
                self.assertTrue(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
                self.assertFalse((directory / "hook-called").exists())
                self.assert_saved(wt, state)

    def test_a_busy_ref_leaves_the_workers_staging_intact(self):
        unlink, sigmask = Path.unlink, signal.pthread_sigmask
        self.addCleanup(sigmask, signal.SIG_SETMASK, sigmask(signal.SIG_BLOCK, {signal.SIGHUP}))
        mask = sigmask(signal.SIG_BLOCK, [])

        def interrupt(how, signals):
            old = sigmask(how, signals)
            if how == signal.SIG_BLOCK and signals:
                raise KeyboardInterrupt
            return old

        def refuse_release(path, **kw):
            if path == index_lock:
                raise PermissionError("cannot release index.lock")
            unlink(path, **kw)

        for name in ("ordinary", "split"):
            with self.subTest(name):
                directory, wt, state = self.checkout(name)
                self.edit(wt)
                if name == "split":
                    self.git(wt, "config", "core.splitIndex", "true")
                    self.git(wt, "update-index", "--split-index")
                    self.git(wt, "config", "splitIndex.sharedIndexExpire", "now")
                index = gitcall.git_dir(wt) / "index"
                before = index.read_bytes(), index.stat().st_mtime_ns
                index_lock = index.with_suffix(".lock")
                ref_lock = self.repo / ".git/refs/heads" / (state["branch"] + ".lock")
                with patch.object(signal, "pthread_sigmask", interrupt), self.assertRaises(KeyboardInterrupt):
                    worktrees.preserve_checkout(state, wt, self.fail)
                self.assertEqual(sigmask(signal.SIG_SETMASK, mask), mask)
                for lock in (index_lock, index.parent / "HEAD.lock", ref_lock):
                    lock.write_text("held\n")
                    self.assertFalse(worktrees.preserve_checkout(state, wt, lambda _: None))
                    if lock == ref_lock:
                        warnings = []
                        with patch.object(Path, "unlink", refuse_release):
                            self.assertFalse(worktrees.preserve_checkout(state, wt, warnings.append))
                        self.assertEqual(sigmask(signal.SIG_SETMASK, mask), mask)
                        self.assertIn("cannot release index.lock", warnings[0])
                        index_lock.unlink()
                    self.assertEqual(lock.read_text(), "held\n")
                    self.assertEqual(self.git(wt, "rev-parse", "HEAD"), state["base_sha"])
                    self.assertEqual(self.git(wt, "show", ":tracked.txt"), "base")
                    self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)
                    lock.unlink()
                self.assertTrue(record.read_state(directory)["checkout_kept"])
                self.assertTrue(worktrees.preserve_checkout(state, wt, self.fail))
                self.assertEqual(self.git(wt, "show", "HEAD:tracked.txt"), "fixed")
                self.assertEqual(self.git(wt, "show", ":tracked.txt"), "fixed")
                self.assertEqual(self.git(wt, "show", ":generated.txt"), "done-when output")
                self.assertEqual(self.git(wt, "diff", "--cached", "--name-only").splitlines(),
                                 ["generated.txt", "venv"])

    def refusing_hooks(self, hooks):
        hooks.mkdir(exist_ok=True)
        for name in ("post-index-change", "reference-transaction"):
            hook = hooks / name
            hook.write_text('#!/bin/sh\ntouch "$HOME/called"\nexit 1\n')
            hook.chmod(0o755)

    def test_saving_in_place_keeps_staged_modes_and_applies_clean_filters(self):
        state = {"repo": str(self.repo), "branch": "main"}
        (self.repo / ".gitattributes").write_text("tracked.txt filter=save\n")
        self.git(self.repo, "add", ".gitattributes")
        self.git(self.repo, "commit", "-qm", "Clean tracked files")
        self.git(self.repo, "config", "filter.save.clean", "sed s/raw/clean/")
        self.git(self.repo, "config", "core.filemode", "false")
        (self.repo / "run").write_text("#!/bin/sh\n")
        self.git(self.repo, "add", "--chmod=+x", "run")
        (self.repo / "tracked.txt").write_text("raw edit\n")
        self.refusing_hooks(self.repo / ".git/hooks")
        self.assertTrue(worktrees.preserve_checkout(state, self.repo, self.fail))
        self.assertFalse((self.root / "called").exists())
        self.assertEqual(self.git(self.repo, "show", "HEAD:tracked.txt"), "clean edit")
        self.assertEqual(self.git(self.repo, "ls-tree", "HEAD", "run").split()[0], "100755")
        self.assertEqual(self.git(self.repo, "diff", "--cached", "--name-only"), "")

    def test_saving_respects_runtime_clean_filters(self):
        hooks = self.root / "hooks"
        self.refusing_hooks(hooks)

        def parameters(clean):
            return {"GIT_CONFIG_PARAMETERS": self.git(
                self.repo, "-c", f"filter.save.clean={clean}", "-c", f"core.hooksPath={hooks}",
                "-c", "core.splitIndex=true", "-c", 'alias.report=!printf "%s" "$GIT_CONFIG_PARAMETERS"',
                "report")}

        count = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "filter.save.required",
                 "GIT_CONFIG_VALUE_0": "true", "GIT_CONFIG_KEY_1": "filter.save.clean",
                 "GIT_CONFIG_VALUE_1": "sed s/raw/counted/"}
        quoted = parameters("sed 's/raw/clean work/'")
        other = self.repo / ".git/index"
        inherited = {"GIT_DIR": str(other.parent), "GIT_WORK_TREE": str(self.repo),
                     "GIT_INDEX_FILE": str(other)}
        for name, env in (("count", count), ("quoted", quoted), ("both", {**count, **quoted}),
                          ("failure", {**count, **parameters("false")})):
            with self.subTest(name):
                directory, wt, state = self.checkout(name)
                (wt / ".gitattributes").write_text("*.txt filter=save\n")
                paths = ("tracked.txt", "new.txt")
                for path in paths:
                    (wt / path).write_text(f"raw {path}\n")
                self.git(wt, "rm", "deleted.txt")
                index = gitcall.git_dir(wt) / "index"
                before, outside = index.read_bytes(), other.read_bytes()
                warnings = []
                with patch.dict(os.environ, env):
                    if name != "failure":
                        expected = {p: self.git(wt, "hash-object", f"--path={p}", p) for p in paths}
                    with patch.dict(os.environ, inherited):
                        saved = worktrees.preserve_checkout(state, wt, warnings.append)
                self.assertFalse((self.root / "called").exists())
                self.assertFalse(list(index.parent.glob("sharedindex.*")))
                self.assertEqual(other.read_bytes(), outside)
                if name == "failure":
                    self.assertFalse(saved)
                    self.assertTrue(record.read_state(directory)["checkout_kept"])
                    self.assertEqual(self.git(wt, "rev-parse", "HEAD"), state["base_sha"])
                    self.assertEqual(index.read_bytes(), before)
                else:
                    self.assertTrue(saved, warnings)
                    for path, blob in expected.items():
                        self.assertEqual(self.git(wt, "rev-parse", f"HEAD:{path}"), blob)
                        self.assertEqual(self.git(wt, "rev-parse", f":{path}"), blob)

    def test_a_racy_index_still_saves_the_edit(self):
        _, wt, state = self.checkout()
        self.git(wt, "config", "core.trustctime", "false")
        self.git(wt, "config", "core.checkStat", "minimal")
        file, stamp = wt / "tracked.txt", 1600000000
        os.utime(file, (stamp, stamp))
        self.git(wt, "add", "tracked.txt")
        os.utime(gitcall.git_dir(wt) / "index", (stamp, stamp))
        file.write_text("edit\n")
        os.utime(file, (stamp, stamp))
        self.assertEqual(self.git(wt, "diff-files", "--name-only"), "tracked.txt")
        self.assertTrue(worktrees.preserve_checkout(state, wt, self.fail))
        self.assertEqual(self.git(wt, "show", "HEAD:tracked.txt"), "edit")

    def test_a_sparse_index_still_saves_the_edit(self):
        (self.repo / "outside").mkdir()
        self.git(self.repo, "mv", "deleted.txt", "outside/file")
        self.git(self.repo, "commit", "-qm", "Outside")
        _, wt, state = self.checkout()
        self.git(wt, "sparse-checkout", "set", "--cone", "--sparse-index")
        (wt / "tracked.txt").write_text("edit\n")
        self.assertTrue(worktrees.preserve_checkout(state, wt, self.fail))
        self.assertEqual(self.git(wt, "show", "HEAD:tracked.txt"), "edit")
        self.assertEqual(self.git(wt, "show", "HEAD:outside/file"), "delete me")

    def test_a_writer_or_same_tip_switch_during_preparation_keeps_its_work(self):
        git = gitcall.git
        for change in ("stage", "mtime", "switch"):
            with self.subTest(change):
                _, wt, state = self.checkout(change)
                (wt / "tracked.txt").write_text("fixed\n")
                index = gitcall.git_dir(wt) / "index"
                stamp = index.stat().st_mtime_ns
                snapshots = []

                def compete(repo, *args, **kw):
                    result = git(repo, *args, **kw)
                    if args[0] == "commit-tree":
                        if change == "stage":
                            (wt / "generated.txt").write_text("concurrent\n")
                            self.git(wt, "add", "generated.txt")
                            os.utime(index, ns=(stamp, stamp))
                        elif change == "mtime":
                            os.utime(index, (1600000000, 1600000000))
                        else:
                            self.git(wt, "symbolic-ref", "HEAD", "refs/heads/main")
                        snapshots.append((index.read_bytes(), index.stat().st_mtime_ns))
                    return result

                with patch.object(gitcall, "git", compete):
                    self.assertFalse(worktrees.preserve_checkout(state, wt, lambda _: None))
                self.assertEqual(snapshots, [(index.read_bytes(), index.stat().st_mtime_ns)])
                self.assertEqual(self.git(wt, "branch", "--show-current"),
                                 "main" if change == "switch" else state["branch"])
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])
                self.assertEqual(self.git(wt, "show", ":tracked.txt"), "base")
                if change == "stage":
                    self.assertEqual(self.git(wt, "show", ":generated.txt"), "concurrent")

    def test_a_changed_tip_refuses_the_update_without_publishing_the_index(self):
        _, wt, state = self.checkout()
        self.edit(wt)
        git, index = gitcall.git, gitcall.git_dir(wt) / "index"
        before = index.read_bytes()
        tip = self.git(wt, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Other work")
        locks = []          # still there when the stop sent under them arrives
        sampler = run.history.Sampler(state["run_id"])
        sampler.start()
        self.addCleanup(sampler.join)
        self.addCleanup(sampler.stop)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(
            signal.SIGTERM, lambda *_: locks.append([*index.parent.glob("*.lock")])))

        def advance(repo, *args, **kw):
            if args[0] == "update-ref":
                self.assertTrue(index.with_suffix(".lock").exists())
                self.assertTrue((index.parent / "HEAD.lock").exists())
                os.kill(os.getpid(), signal.SIGTERM)
                self.git(self.repo, "update-ref", f"refs/heads/{state['branch']}", tip)
            return git(repo, *args, **kw)

        with patch.object(gitcall, "git", advance):
            self.assertFalse(worktrees.preserve_checkout(state, wt, lambda _: None))
        self.assertEqual(locks, [[]])
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), tip)
        self.assertEqual(index.read_bytes(), before)
        self.assertTrue(worktrees.preserve_checkout(state, wt, self.fail))

    def test_commit_refusal_keeps_checkout_and_collector_respects_the_clock(self):
        directory, wt, state = self.checkout()
        self.edit(wt)
        lock = Path(self.git(wt, "rev-parse", "--git-path", f"refs/heads/{state['branch']}.lock"))
        lock.touch()
        self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
        self.assertTrue(record.read_state(directory)["checkout_kept"])
        self.assertNotIn(str(wt), [item["path"] for item in gc.gc_plan()])
        self.assertEqual(gc.gc(lambda _: None), [])
        # An already-planned handback must re-read the hold too.
        candidate = {"action": "remove", "kind": "ended-worktree", "path": str(wt),
                     "run": str(directory), "loose": True, "final": True}
        with patch.object(gc, "gc_candidates", return_value=iter([candidate])):
            self.assertEqual(gc.gc(lambda _: None), [])
        state = record.read_state(directory)
        state["finished_at"] = time.time() - 8 * DAY
        record.save_state(directory, state)
        # Expiry retries saving, never forces away work whose commit still fails.
        self.assertNotIn(str(wt), gc.gc(lambda _: None))
        self.assertEqual((wt / "tracked.txt").read_text(), "fixed\n")
        lock.unlink()
        self.assertIn(str(wt), gc.gc(lambda _: None))
        self.assert_saved(wt, state)

    def test_expiry_spares_a_run_resumed_and_finished_after_planning(self):
        when = time.time() - 32 * DAY
        directory, wt, state = self.checkout(state="error", verdict="ERROR", handed_back=False,
                                             started_at=when, finished_at=when, launched_session=None)
        plan = [item for item in gc.gc_plan() if item["path"] == str(directory)]
        self.assertEqual([item["kind"] for item in plan], ["old-run"])
        with record.recovery_lock(directory):
            state.update(state="running", finished_at=None, verdict=None)
            record.save_state(directory, state)
            (wt / "draft").write_text("new work")
            state.update(state="fail", verdict="FAIL", finished_at=time.time())
            record.save_state(directory, state)

        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(record.read_state(directory)["finished_at"], state["finished_at"])
        self.assertEqual((wt / "draft").read_text(), "new work")
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

    def test_undated_run_expiry_counts_new_files_but_not_the_collectors_lock(self):
        old, changed = (self.checkout(name, started_at=None, finished_at=None, launched_session=None)[0]
                        for name in ("old", "changed"))
        for directory in (old, changed):
            self._age_dir(directory, 32 * DAY)
        plan = [item for item in gc.gc_plan() if item["kind"] == "old-run"]
        self.assertCountEqual([item["path"] for item in plan], [str(old), str(changed)])
        (changed / "result.md").write_text("new result")
        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [str(old)])
        self.assertEqual((changed / "result.md").read_text(), "new result")

    def test_undated_run_survives_publication_while_gc_takes_the_first_recovery_lock(self):
        lock = record.recovery_lock
        for automatic in (False, True):
            for result in ("new", "replacement", "delivery-only"):
                with self.subTest(automatic=automatic, result=result):
                    directory, wt, state = self.checkout(
                        f"{result}-{automatic}", started_at=None, finished_at=None,
                        handed_back=False, launched_session=None)
                    if result != "new":
                        gc.handback.save_result(directory, "old result")
                    self._age_dir(directory, 32 * DAY)
                    plan = [item for item in gc.gc_plan(automatic=automatic)
                            if item.get("run") == str(directory)]
                    self.assertEqual([item["kind"] for item in plan], ["old-run"])

                    def publish_first(path, **kw):
                        if path == directory and not (path / record.RECOVERY_LOCK).exists():
                            with (nullcontext() if result == "delivery-only" else lock(path)):
                                gc.handback.save_result(path, "new result")
                        return lock(path, **kw)

                    with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                            patch.object(gc, "gc_due", return_value=True), \
                            patch.object(record, "recovery_lock", publish_first):
                        removed = self._auto_gc() if automatic else gc.gc(lambda _: None)
                    self.assertEqual(removed, [])
                    self.assertEqual((directory / "result.md").read_text(), "new result")
                    self.assertEqual(record.read_state(directory)["run_id"], directory.name)
                    self.assertTrue(wt.is_dir())
                    self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

    def test_old_run_collection_serializes_with_delivery_writers(self):
        cleanup = gc.worktrees.run_repo_cleanup
        for mode in ("prior-result", "recovery-only", "no-locks"):
            with self.subTest(during_cleanup=mode):
                directory, wt, state = self.checkout(
                    f"during-{mode}", started_at=None, finished_at=None,
                    handed_back=False, launched_session=None)
                if mode == "prior-result":
                    gc.handback.save_result(directory, "prior")
                elif mode == "recovery-only":
                    with record.recovery_lock(directory):
                        pass
                self._age_dir(directory, 34 * DAY)
                saved = []

                def deliver():
                    with gc.handback.delivery_lock(directory, wait=False) as held:
                        if held:
                            gc.handback.save_result(directory, "updated result")
                            saved.append((directory / "result.md").read_text())

                def during_cleanup(*args, **kwargs):
                    with ThreadPoolExecutor(1) as pool:
                        pool.submit(deliver).result()
                    return cleanup(*args, **kwargs)

                with patch.object(gc.worktrees, "run_repo_cleanup", during_cleanup):
                    removed = gc.gc(lambda _: None)
                self.assertEqual(saved, [])
                self.assertEqual(removed, [str(directory)])
                self.assertFalse(directory.exists())
                self.assertFalse(wt.exists())
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

        delivery_lock = gc.handback.delivery_lock
        for mode in ("first-delivery", "existing-delivery"):
            with self.subTest(before_delivery_lock=mode):
                directory, wt, state = self.checkout(
                    f"race-{mode}", started_at=None, finished_at=None,
                    handed_back=False, launched_session=None)
                with record.recovery_lock(directory):
                    if mode == "existing-delivery":
                        gc.handback.save_result(directory, "prior")
                self._age_dir(directory, 34 * DAY)
                published = False

                def publish_before_lock(path, *args, **kwargs):
                    nonlocal published
                    if path == directory and not published:
                        published = True
                        with delivery_lock(path):
                            gc.handback.save_result(path, "new result")
                    return delivery_lock(path, *args, **kwargs)

                with patch.object(gc.handback, "delivery_lock", publish_before_lock):
                    self.assertEqual(gc.gc(lambda _: None), [])
                self.assertEqual((directory / "result.md").read_text(), "new result")
                self.assertTrue(wt.is_dir())
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

        when = time.time() - 34 * DAY
        busy_dir, busy_wt, _ = self.checkout("busy-delivery", started_at=when, finished_at=when,
                                             handed_back=False, launched_session=None)
        gc.handback.save_result(busy_dir, "prior")
        acquired, release = threading.Event(), threading.Event()

        def hold_delivery():
            with gc.handback.delivery_lock(busy_dir):
                acquired.set()
                release.wait()

        with ThreadPoolExecutor(1) as pool:
            holder = pool.submit(hold_delivery)
            try:
                self.assertTrue(acquired.wait(timeout=5))
                self.assertEqual(gc.gc(lambda _: None), [])
            finally:
                release.set()
                holder.result()
        self.assertEqual((busy_dir / "result.md").read_text(), "prior")
        self.assertTrue(busy_wt.is_dir())

        linked_dir, _, _ = self.checkout("linked-delivery", started_at=when, finished_at=when,
                                         handed_back=False, launched_session=None)
        outside = self.root / "outside-delivery.lock"
        (linked_dir / record.DELIVERY_LOCK).symlink_to(outside)
        self.assertEqual(gc.gc(lambda _: None), [str(busy_dir)])
        self.assertTrue(linked_dir.is_dir())
        self.assertFalse(outside.exists())

    def test_undated_run_survives_a_seat_notice_appended_after_planning(self):
        delivery = gc.handback.delivery_lock
        for automatic in (False, True):
            for mode in ("after-plan", "existing-recovery", "during-delivery-lock", "first-delivery-lock"):
                with self.subTest(automatic=automatic, mode=mode):
                    directory, wt, state = self.checkout(
                        f"notice-{mode}-{automatic}", started_at=None, finished_at=None,
                        handed_back=False, launched_session=None)
                    if mode != "first-delivery-lock":
                        gc.handback.save_result(directory, "prior")
                    if mode == "existing-recovery":
                        with record.recovery_lock(directory):
                            pass
                    self._age_dir(directory, 34 * DAY)
                    plan = [item for item in gc.gc_plan(automatic=automatic)
                            if item.get("run") == str(directory)]
                    self.assertEqual([item["kind"] for item in plan], ["old-run"])

                    def save_notice():
                        gc.handback.save_result(directory, notices=["new handback notice"])

                    if mode in ("after-plan", "existing-recovery"):
                        stamp = directory.stat().st_mtime_ns
                        save_notice()
                        self.assertEqual(directory.stat().st_mtime_ns, stamp)

                    raced = []

                    def append_before_lock(path, *args, **kw):
                        if path == directory and not raced and mode in ("during-delivery-lock", "first-delivery-lock"):
                            raced.append(True)
                            with patch.object(gc.handback, "delivery_lock", delivery):
                                save_notice()
                        return delivery(path, *args, **kw)

                    with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                            patch.object(gc, "gc_due", return_value=True), \
                            patch.object(gc.handback, "delivery_lock", append_before_lock):
                        removed = self._auto_gc() if automatic else gc.gc(lambda _: None)
                    self.assertEqual(removed, [])
                    result = directory / "result.md"
                    self.assertIn("new handback notice", result.read_text())
                    self.assertEqual(record.read_state(directory)["run_id"], directory.name)
                    self.assertTrue(wt.is_dir())
                    self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])
                    # A fresh pass also spares the run whose notice was appended in place.
                    with patch.object(gc, "gc_due", return_value=True):
                        self.assertNotIn(str(directory),
                                         self._auto_gc() if automatic else gc.gc(lambda _: None))
                    self.assertIn("new handback notice", result.read_text())

    def test_whole_run_keeps_both_locks_until_the_receipt_and_contents_are_gone(self):
        directory = config.RUNS / "acme-smoke"
        directory.mkdir()
        record.save_state(directory, {
            "run_id": directory.name, "repo": str(config.TMP / "smoke-repo"),
            "state": "error", "finished_at": time.time() - 8 * DAY, "pid": 99999999,
        })
        result = directory / "result.md"
        result.write_text("prior")
        nested = directory / "logs"
        nested.mkdir()
        (nested / "busy").touch()
        (nested / "outside").symlink_to(self.repo)
        (directory / "outside").symlink_to(self.repo)
        locks = {record.DELIVERY_LOCK, record.RECOVERY_LOCK}
        scan, unlink = os.scandir, os.unlink

        def order(entry):
            return entry.name not in locks, entry.name != "run.json"

        def locks_first(fd):
            entries = scan(fd)
            if isinstance(fd, int) and os.path.samefile(fd, directory):
                with entries:
                    return nullcontext(iter(sorted(entries, key=order)))
            return entries

        def fail_child(name, **kwargs):
            if name == "busy":
                raise PermissionError(name)
            unlink(name, **kwargs)

        def arrive_after_unlock(name, **kwargs):
            unlink(name, **kwargs)
            if name in locks:
                if not unlocked:
                    self.assertEqual(set(os.listdir(directory)), locks - {name})
                    result.write_text("fresh notice")
                unlocked.add(name)

        unlocked = set()
        with patch.object(os, "scandir", locks_first):
            with patch.object(os, "unlink", fail_child):
                self.assertEqual(gc.gc(lambda _: None), [])
            self.assertTrue(record.read_state(directory))
            self.assertTrue(all((directory / name).exists() for name in locks))
            with patch.object(os, "unlink", arrive_after_unlock):
                self.assertEqual(gc.gc(lambda _: None), [])
        self.assertEqual(unlocked, locks)
        self.assertEqual(result.read_text(), "fresh notice")
        self.assertEqual((self.repo / "tracked.txt").read_text(), "base\n")

    def test_throwaway_removal_rechecks_eligibility_for_stale_plans(self):
        now = time.time()
        old = now - 8 * DAY
        cases = (
            ("fresh-finish", {"state": "fail", "finished_at": now}),
            ("fresh-handback", {"state": "fail", "finished_at": now, "handback_pending": True}),
            ("aged-handback", {"handback_pending": True}),
            ("aged-inbox", {"pending_inbox": ["note"]}),
        )
        for name, updates in cases:
            with self.subTest(name):
                directory = config.RUNS / f"acme-{name}"
                unchanged = config.RUNS / f"acme-{name}-unchanged"
                for path in (directory, unchanged):
                    path.mkdir()
                    record.save_state(path, {
                        "run_id": path.name, "repo": str(config.TMP / "smoke-repo"),
                        "state": "error", "finished_at": old, "started_at": old, "pid": 99999999,
                    })
                real = gc.retention.fingerprint
                published = False

                def fingerprint(path):
                    nonlocal published
                    if path == directory / "run.json" and not published:
                        published = True
                        state = record.read_state(directory)
                        state.update(updates)
                        record.save_state(directory, state)
                        (directory / "result.md").write_text(f"result for {name}")
                    return real(path)

                with patch.object(gc.retention, "fingerprint", fingerprint):
                    plan = [item for item in gc.gc_plan()
                            if item.get("run") in {str(directory), str(unchanged)}]
                self.assertCountEqual([(item["kind"], item["run"]) for item in plan],
                                      [("throwaway-run", str(directory)),
                                       ("throwaway-run", str(unchanged))])
                self.assertEqual([item["run"] for item in gc.gc_plan()
                                  if item.get("run") in {str(directory), str(unchanged)}],
                                 [str(unchanged)])
                with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                    removed = gc.gc(lambda _: None)
                self.assertEqual(removed, [str(unchanged)])
                self.assertFalse(unchanged.exists())
                self.assertEqual((directory / "result.md").read_text(), f"result for {name}")
                self.assertEqual(record.read_state(directory)["run_id"], directory.name)

        # Disk pressure keeps its shorter throwaway age while still enforcing eligibility.
        under_pressure = config.RUNS / "acme-pressure"
        under_pressure.mkdir()
        record.save_state(under_pressure, {
            "run_id": under_pressure.name, "repo": str(config.TMP / "smoke-repo"),
            "state": "error", "finished_at": now - 2 * DAY, "started_at": now - 2 * DAY,
            "pid": 99999999,
        })
        with patch.object(gc, "disk_pressure", return_value=(99, 85)):
            plan = [item for item in gc.gc_plan() if item.get("run") == str(under_pressure)]
            self.assertEqual([item["kind"] for item in plan], ["throwaway-run"])
            with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                self.assertEqual(gc.gc(lambda _: None), [str(under_pressure)])
        self.assertFalse(under_pressure.exists())

        # A delivery writer racing under the recovery lock cannot commit a lost handback,
        # and a held delivery lock defers throwaway removal.
        for held_first in (False, True):
            with self.subTest(held_first=held_first):
                raced = config.RUNS / f"acme-delivery-{held_first}"
                raced.mkdir()
                state = {
                    "run_id": raced.name, "repo": str(config.TMP / "smoke-repo"),
                    "state": "fail", "finished_at": old, "started_at": old,
                    "pid": 99999999, "launched_session": "acme",
                }
                record.save_state(raced, state)
                result = raced / "result.md"
                result.write_text("owed")
                plan = [item for item in gc.gc_plan() if item.get("run") == str(raced)]
                self.assertEqual([item["kind"] for item in plan], ["throwaway-run"])
                if held_first:
                    locked, release = threading.Event(), threading.Event()

                    def hold_delivery():
                        with gc.handback.delivery_lock(raced):
                            gc.handback.mark_delivery(raced, state, handback_pending=True)
                            locked.set()
                            release.wait(5)

                    with ThreadPoolExecutor(1) as pool:
                        worker = pool.submit(hold_delivery)
                        self.assertTrue(locked.wait(5))
                        try:
                            with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                                self.assertEqual(gc.gc(lambda _: None), [])
                        finally:
                            release.set()
                            worker.result(timeout=5)
                    self.assertTrue(result.is_file())
                    self.assertTrue(record.read_state(raced)["handback_pending"])
                else:
                    real = gc.retention.fingerprint
                    committed = []

                    def deliver():
                        with gc.handback.delivery_lock(raced, wait=False) as held:
                            return (bool(gc.handback.mark_delivery(raced, state, handback_pending=True))
                                    if held else False)

                    def snapshot(path):
                        stamp = real(path)
                        if path == raced / "run.json" and str(raced) in record.held_locks():
                            committed.append(pool.submit(deliver).result(timeout=5))
                        return stamp

                    with ThreadPoolExecutor(1) as pool, \
                            patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                            patch.object(gc.retention, "fingerprint", snapshot):
                        self.assertEqual(gc.gc(lambda _: None), [str(raced)])
                    self.assertEqual(committed, [False])
                    self.assertFalse(raced.exists())

    def mixed_edit(self, wt):
        (wt / "tracked.txt").write_text("only in index\n")
        self.git(wt, "add", "tracked.txt")
        (wt / "tracked.txt").write_text("only on disk\n")

    def refuse_save(self, wt, state):
        self.mixed_edit(wt)
        self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))

    def stop_and_keep(self, directory):
        with patch.object(gc.stop, "_stop_processes"), patch.object(gc.handback, "redress_seat"), \
                patch.object(record, "process_active", return_value=False):
            gc.stop.end(directory, keep=True, why="fixture", log=lambda _: None)
        stopped = record.read_state(directory)
        self.assertTrue(stopped["stop_kept"])
        self.assertFalse(stopped.get("checkout_kept"))

    def test_first_collection_after_a_month_saves_or_keeps_a_stopped_checkout(self):
        directory, wt, state = self.checkout(state="running", verdict=None, launched_session=None)
        self.mixed_edit(wt)
        self.stop_and_keep(directory)
        with patch.object(time, "time", return_value=time.time() + 35 * DAY), \
                patch.object(gc, "gc_due", return_value=True):
            for automatic in (False, True):
                plan = [item for item in gc.gc_plan(automatic=automatic)
                        if item.get("run") == str(directory)]
                self.assertEqual([(item["kind"], item["path"]) for item in plan],
                                 [("ended-worktree", str(wt))])
                self.assertNotIn("retry_save", plan[0])
            self._auto_gc()
            self.assertTrue(record.read_state(directory)["checkout_kept"])
            self.assertEqual(self.git(wt, "show", ":tracked.txt"), "only in index")
            self.assertEqual((wt / "tracked.txt").read_text(), "only on disk\n")
            self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])
            self.assertTrue(next(item for item in gc.gc_plan(automatic=True)
                                 if item["path"] == str(wt))["retry_save"])

    def test_expiring_a_stop_leaves_the_branch_saved_after_a_week(self):
        directory, wt, state = self.checkout(state="running", verdict=None, launched_session=None)
        self.edit(wt)
        self.stop_and_keep(directory)
        now = time.time()
        with patch.object(gc, "gc_due", return_value=True):
            for days in (8, 35):
                with patch.object(time, "time", return_value=now + days * DAY):
                    self._auto_gc()
                self.assertEqual(directory.exists(), days == 8)
                self.assert_saved(wt, state)

    def test_expiry_rechecks_a_kept_stop_after_planning(self):
        directory, wt, state = self.checkout(state="error", verdict="ERROR", launched_session=None)
        self.edit(wt)
        plan = [item for item in gc.gc_plan(now=time.time() + 35 * DAY)
                if item.get("run") == str(directory)]
        self.assertEqual([item["kind"] for item in plan], ["old-run"])
        self.stop_and_keep(directory)
        # The stop can land between reading the state and taking its fingerprint.
        plan[0]["state_identity"] = gc.retention.fingerprint(directory / "run.json")
        with patch.object(time, "time", return_value=time.time() + 35 * DAY), \
                patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue(directory.is_dir())
        self.assertEqual((wt / "tracked.txt").read_text(), "fixed\n")
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

    def test_expiry_respects_a_save_failure_after_planning(self):
        for mode in ("manual", "automatic"):
            with self.subTest(mode), patch.object(gc, "gc_due", return_value=True):
                self.check_expiry_after_retry(mode)

    def check_expiry_after_retry(self, mode):
        when = time.time() - 31 * DAY
        directory, wt, state = self.checkout(mode, started_at=when, finished_at=when, launched_session=None)
        plan = [item for item in gc.gc_plan() if item["path"] == str(directory)]
        self.assertEqual([item["kind"] for item in plan], ["old-run"])
        self.refuse_save(wt, state)

        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        for automatic in (False, True):
            items = gc.gc_plan(automatic=automatic)
            self.assertEqual([(item["kind"], item["path"]) for item in items
                              if item.get("run") == str(directory)], [("ended-worktree", str(wt))])
        self._auto_gc()
        self.assertTrue(record.read_state(directory)["checkout_kept"])
        self.assertEqual(self.git(wt, "show", ":tracked.txt"), "only in index")
        self.assertEqual((wt / "tracked.txt").read_text(), "only on disk\n")
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

        (wt / "tracked.txt").write_text("resolved\n")
        self.git(wt, "add", "tracked.txt")
        self.assertIn(str(wt), gc.gc(lambda _: None))
        self.assertFalse(wt.exists())
        tip = self.git(self.repo, "rev-parse", state["branch"])
        self.assertEqual(self.git(self.repo, "show", f"{tip}:tracked.txt"), "resolved")
        removed = self._auto_gc() if mode == "automatic" else gc.gc(lambda _: None)
        self.assertIn(str(directory), removed)
        self.assertFalse(directory.exists())
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), tip)

    def test_gc_stops_a_gone_job_but_keeps_the_checkout_it_could_not_save(self):
        directory, wt, state = self.checkout(state="error", verdict=None, job_id="acme")
        other, disposable, _ = self.checkout("fix-ui", state="error", verdict=None, job_id="acme")
        tracked = wt / "tracked.txt"
        tracked.write_text("staged\n")
        self.git(wt, "add", "tracked.txt")
        tracked.write_text("local\n")
        self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))

        job = config.JOBS / "acme"
        job.mkdir()
        tasks = [{"name": f"{path.name}.md", "state": "running", "run_id": path.name}
                 for path in (directory, other)]
        gc.jobs.save_job(job, {"job_id": job.name, "started_at": time.time(), "pid": 4240, "tasks": tasks})
        with patch.object(time, "time", return_value=time.time() + 35 * DAY), \
                patch.object(gc.stop, "_stop_processes"), patch.object(orch, "stop_scope"), \
                patch.object(record, "process_active", return_value=False), \
                patch.object(gc.handback, "redress_seat"):
            self.assertIn(str(job), gc.gc(lambda _: None))
        receipt = gc.jobs.read_job(job)
        self.assertTrue(receipt["finished_at"])
        self.assertEqual([task["state"] for task in receipt["tasks"]], ["stopped", "stopped"])
        self.assertFalse(disposable.exists())
        stopped = record.read_state(directory)
        self.assertEqual(stopped["state"], "stopped")
        self.assertTrue(stopped["stop_kept"])
        self.assertEqual(tracked.read_text(), "local\n")
        self.assertEqual(self.git(wt, "show", ":tracked.txt"), "staged")
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

    def test_uncertain_flags_cannot_release_a_kept_checkout(self):
        when = time.time() - 31 * DAY
        directory, wt, state = self.checkout(started_at=when, finished_at=when, launched_session=None)
        old = [item for item in gc.gc_plan() if item.get("run") == str(directory)]
        state["checkout_kept"] = True
        record.save_state(directory, state)
        retry = [item for item in gc.gc_plan() if item.get("run") == str(directory)]
        self.assertEqual([item["kind"] for item in old + retry], ["old-run", "ended-worktree"])
        (wt / "tracked.txt").write_text("unsaved\n")
        for flag in ("merged", "scratch"):
            with self.subTest(flag):
                record.save_state(directory, {**state, flag: "false"})
                for plan in (old, retry):
                    with patch.object(gc, "gc_candidates", return_value=iter(plan)):
                        self.assertEqual(gc.gc(lambda _: None), [])
                for ending in ("blocked", "pass"):
                    record.save_state(directory, {**state, "state": ending, flag: "false"})
                    self.assertFalse(any(item.get("run") == str(directory)
                                         for item in gc.gc_plan() + gc.sweep_plan()))
                self.assertEqual((wt / "tracked.txt").read_text(), "unsaved\n")
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

    def test_expiry_needs_proof_the_kept_checkout_is_gone(self):
        when = time.time() - 31 * DAY
        directory, wt, state = self.checkout(started_at=when, finished_at=when, launched_session=None,
                                             checkout_kept=True)
        self.git(self.repo, "worktree", "remove", str(wt))
        plan = [item for item in gc.gc_plan() if item["path"] == str(directory)]
        self.assertEqual([item["kind"] for item in plan], ["old-run"])
        wt.symlink_to(self.root / "missing")
        with patch.object(gc, "gc_candidates", return_value=iter(plan)):
            self.assertEqual(gc.gc(lambda _: None), [])
        self.assertTrue(directory.is_dir())
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), state["base_sha"])

        lstat = Path.lstat

        def unreadable(path):
            if path == wt:
                raise PermissionError
            return lstat(path)

        with patch.object(Path, "lstat", unreadable):
            self.assertNotIn(str(directory), [item["path"] for item in gc.gc_plan()])

    def test_work_only_in_the_index_is_kept(self):
        directory, wt, state = self.checkout()
        (wt / "tracked.txt").write_text("staged work\n")
        self.git(wt, "add", "tracked.txt")
        (wt / "tracked.txt").write_text("base\n")
        self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
        self.assertEqual(self.git(wt, "show", ":tracked.txt"), "staged work")
        self.assertTrue(record.read_state(directory)["checkout_kept"])

    def test_a_commit_in_a_replacement_clone_cannot_allow_removal(self):
        directory, wt, state = self.checkout()
        original = self.git(self.repo, "rev-parse", state["branch"])
        self.git(self.repo, "worktree", "remove", str(wt))
        self.git(self.repo, "clone", "-q", "--no-local", str(self.repo), str(wt))
        self.git(wt, "checkout", "-qb", state["branch"])
        self.git(wt, "config", "user.name", "Fixture")
        self.git(wt, "config", "user.email", "fixture@localhost")
        (wt / "tracked.txt").write_text("replacement work\n")
        self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
        self.assertEqual((wt / "tracked.txt").read_text(), "replacement work\n")
        self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), original)
        self.assertTrue(record.read_state(directory)["checkout_kept"])

    def test_off_branch_or_unfinished_git_operation_keeps_checkout(self):
        for mode in ("detached", "other-branch", "rebase", "merge"):
            with self.subTest(mode=mode):
                directory, wt, state = self.checkout(mode, finished_at=time.time() - 8 * DAY)
                original = self.git(wt, "rev-parse", "HEAD")
                if mode == "detached":
                    self.git(wt, "checkout", "--detach")
                elif mode == "other-branch":
                    self.git(wt, "checkout", "-qb", "other-work")
                else:
                    (self.repo / "tracked.txt").write_text(f"target changed during {mode}\n")
                    self.git(self.repo, "commit", "-qam", "Target change")
                    (wt / "tracked.txt").write_text("branch changed\n")
                    self.git(wt, "commit", "-qam", "Branch change")
                    result = self.git(wt, mode, "main", check=False)
                    self.assertNotEqual(result.returncode, 0)
                    original = self.git(self.repo, "rev-parse", state["branch"])
                (wt / "resolution.txt").write_text("unfinished work\n")
                self.assertFalse(worktrees.stop_checkout(state, lambda _: None, keep_branch=True))
                with patch.object(gc, "unremovable", return_value=True):
                    self.assertNotIn(str(wt), gc.gc(lambda _: None))
                self.assertEqual(self.git(self.repo, "rev-parse", state["branch"]), original)
                self.assertEqual((wt / "resolution.txt").read_text(), "unfinished work\n")
                self.assertTrue(record.read_state(directory)["checkout_kept"])

    def test_removal_dropping_branch_discards_work_as_before(self):
        for name, merged in (("stop", False), ("merged", True)):
            directory, wt, state = self.checkout(name, merged=merged, checkout_kept=True)
            self.edit(wt)
            self.git(wt, "checkout", "--detach")
            self.assertTrue(worktrees.drop_checkout(state, keep_branch=False))
            self.assertFalse(wt.exists())
            self.assertNotEqual(self.git(self.repo, "rev-parse", "--verify", state["branch"],
                                         check=False).returncode, 0)

    def test_an_inherited_git_dir_changes_only_the_runs_own_repository(self):
        other, gone = self.root / "other", self.root / "gone"
        self.git(self.root, "clone", "-q", str(self.repo), str(other))
        self.git(other, "branch", "ak/shared")
        self.git(other, "worktree", "add", "-q", "--detach", str(gone))
        shutil.rmtree(gone)             # a prune in the other repository would forget it

        def contents():
            return self.git(other, "for-each-ref"), self.git(other, "worktree", "list")

        before = contents()
        for name in ("shared", "absent"):
            with self.subTest(name):
                _, wt, state = self.checkout(name)
                with patch.dict(os.environ, GIT_DIR=str(other / ".git")):
                    self.assertTrue(worktrees.stop_checkout(state, self.fail))
                self.assertFalse(wt.exists())
                self.assertEqual(contents(), before)
                self.assertEqual(self.git(self.repo, "branch", "--list", state["branch"]), "")
                self.assertEqual(len(self.git(self.repo, "worktree", "list").splitlines()), 1)

    def _age_dir(self, path, age=2 * DAY):
        stamp = time.time() - age
        if not path.is_symlink() and path.is_dir() and path.parent == config.RUNS:
            for child in path.iterdir():
                os.utime(child, (stamp, stamp), follow_symlinks=False)
        os.utime(path, (stamp, stamp), follow_symlinks=False)
        return path

    def _auto_gc(self, report=None):
        with patch.object(gc, "pack_repositories"), patch.object(gc, "forget_failed_units"), \
                patch.object(gc, "stop_test_units"), \
                patch.object(gc.retention, "process_dirs", return_value=[]):
            return gc.gc(report or (lambda _: None), automatic=True)

    def _preview(self, *argv):
        out = io.StringIO()
        with patch.object(gc.retention, "process_dirs", return_value=[]), redirect_stdout(out):
            self.assertEqual(gc.cmd_gc(list(argv)), 0)
        return out.getvalue()

    def test_automatic_preview_excludes_a_save_retry_from_the_estimate(self):
        when = time.time() - 8 * DAY
        ended = dict(started_at=when - 5, finished_at=when, pid=99999999, launched_session=None)
        directory, wt, state = self.checkout("held", **ended, delivery_sha="a" * 40,
                                             pr="https://github.com/acme/widgets/pull/1")
        self.refuse_save(wt, state)
        self.assertTrue(record.read_state(directory)["checkout_kept"])

        def snapshot():
            files = [*config.RUNS.glob("*/run.json"), *config.WT.glob("*/*"),
                     *self.repo.glob(".git/worktrees/*/index")]
            return self.git(self.repo, "show-ref", "--heads"), {p: p.read_bytes() for p in files}

        def check(size, *flags):
            before = snapshot()
            preview = self._preview(*flags)
            self.assertEqual(snapshot(), before)
            self.assertIn(f"would retry saving ended-worktree {wt} and remove it only if the save succeeds",
                          preview)
            self.assertNotIn(f"would remove ended-worktree {wt}", preview)
            self.assertNotIn(f"would remove remote-branch {state['branch']}", preview)
            self.assertIn(f"incomplete estimate of {size} bytes of file data", preview)
            return preview

        check(0, "--automatic", "--dry-run")
        manual = self._preview("--dry-run")
        self.assertIn(f"would remove ended-worktree {wt}", manual)
        self.assertIn(f"would remove remote-branch {state['branch']}", manual)

        self.git(wt, "add", "tracked.txt")  # The retry could now succeed.
        _, clean, _ = self.checkout("clean", **ended)
        report = config.STATE / "model-unused.json"
        report.write_text("{}\n")
        size = sum(p.stat().st_blocks for p in [*clean.iterdir(), report]) * 512
        self.assertGreater(size, 0)
        preview = check(size, "--dry-run", "--automatic")
        self.assertIn(f"would remove ended-worktree {clean}", preview)
        self.assertIn(f"would remove model-report {report}", preview)
        self.assertTrue(report.exists())

    def test_automatic_orphan_cleanup_keeps_unexplained_contents_and_removes_empty(self):
        docs = config.WT / "acme-docs"
        hidden = config.WT / "acme-hidden"
        links = config.WT / "acme-links"
        nested = config.WT / "acme-nested"
        unreadable_child = config.WT / "acme-unreadable-child"
        broken_git = config.WT / "acme-broken-git"
        cut = config.WT / "acme-cut"
        empty = config.WT / "acme-empty"
        fresh = config.WT / "acme-fresh"
        writing = config.WT / "acme-writing"
        busy = config.WT / "acme-busy"
        leftover = config.WT / "acme-leftover"
        seat = config.WT / "acme-seat"
        for folder in (docs, hidden, links, nested, unreadable_child, broken_git,
                       empty, fresh, writing, busy, leftover):
            folder.mkdir(parents=True)
        (docs / "only.txt").write_bytes(b"draft")
        (hidden / ".secret").write_bytes(b"hidden")
        outside = self.root / "outside.txt"
        outside.write_bytes(b"keep")
        (links / "ext").symlink_to(outside)
        (links / "broken").symlink_to(self.root / "missing")
        # Plain folder with bare-repo-looking files: Git must not probe HEAD or follow commondir.
        head = links / "HEAD"
        head.write_text("ref: refs/heads/main\n")
        (links / "commondir").symlink_to(outside)
        deep = nested / "group" / "repo"
        deep.mkdir(parents=True)
        self.git(deep, "init", "-q")
        locked = unreadable_child / "locked"
        locked.mkdir()
        (locked / "inside").write_bytes(b"locked")
        locked.chmod(0o000)
        self.addCleanup(lambda p=locked: os.path.lexists(p) and p.chmod(0o700))
        (broken_git / ".git").symlink_to(self.root / "missing-git")
        # Interrupted removal (`.git` already gone) and a real clean linked worktree.
        with patch.dict(os.environ, {"GIT_COMMITTER_DATE": f"@{int(time.time() - 2 * DAY)}"}):
            self.git(self.repo, "worktree", "add", "-q", "--detach", str(cut))
            self.git(self.repo, "worktree", "add", "-qb", "seat/acme", str(seat))
        (cut / "leftover.txt").write_bytes(b"interrupted")
        (cut / ".git").unlink()
        (config.RUNS / writing.name).mkdir()
        (config.RUNS / writing.name / "run.tmp").write_text("{")
        config._write_json(config.STATE / "gc-leftovers.json", {str(leftover): time.time()})
        extra_kept = []
        if os.geteuid() != 0:
            for name, mode in (("acme-shut", 0o000), ("acme-exec", 0o100), ("acme-read", 0o400)):
                folder = config.WT / name
                folder.mkdir()
                (folder / "hidden.txt").write_bytes(b"unreadable")
                self._age_dir(folder)
                folder.chmod(mode)
                self.addCleanup(lambda p=folder: os.path.lexists(p) and p.chmod(0o700))
                extra_kept.append(folder)
            bad_git = config.WT / "acme-bad-git"
            bad_git.mkdir()
            (bad_git / ".git").write_bytes(b"gitdir: /nowhere\n")
            (bad_git / ".git").chmod(0o000)
            self.addCleanup(lambda p=bad_git / ".git": os.path.lexists(p) and p.chmod(0o600))
            self._age_dir(bad_git)
            extra_kept.append(bad_git)
        for folder in (docs, hidden, links, nested, unreadable_child, broken_git, cut,
                       empty, writing, busy, leftover, seat):
            self._age_dir(folder)
        index = Path(self.git(seat, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        self._age_dir(index)
        for f in (head, outside):
            os.utime(f, (1000000000, 1000000000))
        atimes = {p: p.lstat().st_atime_ns for p in (docs, hidden, links, nested, head, outside)}
        kept = [docs, hidden, links, nested, unreadable_child, broken_git, cut, fresh, *extra_kept]
        skipped = (writing, busy, leftover)
        with patch.object(gc.retention, "process_paths", return_value={str(busy)}):
            preview = self._preview("--automatic", "--dry-run")
            for folder in (empty, seat):
                self.assertIn(f"gc: would remove orphan-worktree {folder}: no run record", preview)
            for folder in kept:
                self.assertIn(f"gc: would keep worktree {folder}: no run record, ", preview)
            for folder in skipped:
                self.assertNotIn(str(folder), preview)
            removed = self._auto_gc()
        self.assertEqual(set(removed), {str(empty), str(seat)})
        self.assertFalse(empty.exists())
        self.assertFalse(seat.exists())
        self.assertNotIn(str(seat), self.git(self.repo, "worktree", "list", "--porcelain"))
        for folder in (*kept, *skipped):
            self.assertTrue(folder.is_dir(), folder)
        for folder, before in atimes.items():
            self.assertEqual(folder.lstat().st_atime_ns, before, folder)
        self.assertEqual((docs / "only.txt").read_bytes(), b"draft")
        self.assertEqual((hidden / ".secret").read_bytes(), b"hidden")
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertTrue((deep / ".git" / "HEAD").is_file())
        # Explicit manual cleanup preserves its handling of interrupted worktree removal
        # and still checks Git activity (`last_used`) for folders without `.git`.
        bare = config.WT / "acme.git"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(bare))
        self.git(self.repo, "push", "-q", str(bare), "main")
        self.git(bare, "update-ref", "--create-reflog", "HEAD", "refs/heads/main")
        self._age_dir(bare)
        with patch.object(gc.retention, "process_dirs", return_value=[]):
            manual = gc.gc(lambda _: None)
        self.assertIn(str(cut), manual)
        self.assertFalse(cut.exists())
        self.assertNotIn(str(bare), manual)
        self.assertTrue((bare / "HEAD").is_file())

    def test_automatic_empty_orphan_becoming_populated_stays_without_recursing(self):
        planned_dir = config.WT / "acme-planned"
        planned_dir.mkdir()
        self._age_dir(planned_dir)
        with patch.object(gc.retention, "process_dirs", return_value=[]):
            plan = [item for item in gc.gc_plan(automatic=True) if item["path"] == str(planned_dir)]
        self.assertEqual(len(plan), 1)
        (planned_dir / "draft.txt").write_bytes(b"arrived-after-plan")
        with patch.object(gc, "gc_candidates", return_value=iter(plan)), \
                patch.object(gc, "clear_tree", side_effect=AssertionError("must not recurse")):
            self.assertEqual(self._auto_gc(), [])
        self.assertEqual((planned_dir / "draft.txt").read_bytes(), b"arrived-after-plan")
        # Even if a file arrives after the final recheck, rmdir refuses and never recurses.
        (config.STATE / "gc.json").unlink(missing_ok=True)
        raced = config.WT / "acme-raced"
        raced.mkdir()
        self._age_dir(raced)
        real_rmdir = os.rmdir
        calls = []

        def populate_then_rmdir(target, *args, **kwargs):
            if target == raced.name:
                calls.append(target)
                (raced / ".late").write_bytes(b"arrived-before-rmdir")
            return real_rmdir(target, *args, **kwargs)

        with patch.object(os, "rmdir", side_effect=populate_then_rmdir), \
                patch.object(gc, "clear_tree", side_effect=AssertionError("must not recurse")), \
                patch.object(gc, "left_behind", side_effect=AssertionError("must not fall back")):
            self.assertEqual(self._auto_gc(), [])
        self.assertEqual(calls, [raced.name])
        self.assertEqual((raced / ".late").read_bytes(), b"arrived-before-rmdir")
        self.assertEqual(gc.leftovers(), {})
        # An empty-only plan must neither count newly arrived data nor escalate to clear_tree.
        (config.STATE / "gc.json").unlink(missing_ok=True)
        restored = config.WT / "acme-restored"
        with patch.dict(os.environ, {"GIT_COMMITTER_DATE": f"@{int(time.time() - 2 * DAY)}"}):
            self.git(self.repo, "worktree", "add", "-qb", "seat/restored", str(restored))
        (self.repo / ".git" / "info" / "exclude").write_text("*.local\n")
        (restored / "draft.local").write_bytes(b"x" * 16384)
        self._age_dir(restored)
        self._age_dir(Path(self.git(restored, "rev-parse", "--path-format=absolute",
                                    "--git-path", "index")))
        saved = restored.rename(self.root / "saved-checkout")
        restored.mkdir()
        self._age_dir(restored)
        with patch.object(gc.retention, "process_dirs", return_value=[]):
            empty_plan = [item for item in gc.gc_plan(automatic=True)
                          if item["path"] == str(restored)]
        self.assertEqual(len(empty_plan), 1)
        shutil.copytree(saved, restored, dirs_exist_ok=True)
        shutil.rmtree(saved)
        with patch.object(gc, "gc_plan", return_value=empty_plan):
            self.assertIn("estimate of 0 bytes of file data", self._preview("--automatic", "--dry-run"))
        with patch.object(gc, "gc_candidates", return_value=iter(empty_plan)), \
                patch.object(gc, "clear_tree", side_effect=AssertionError("must not recurse")):
            self.assertEqual(self._auto_gc(), [])
        self.assertEqual((restored / "draft.local").read_bytes(), b"x" * 16384)

    def _unfinished_sibling(self, admin, *, name="old-scratch", head=None):
        dead = admin.with_name(name)
        (dead / "logs").mkdir(parents=True)
        (dead / "refs").mkdir()
        for entry in ("commondir", "gitdir", "locked", "index.lock", "logs/HEAD"):
            (dead / entry).write_bytes(b"")
        commit = self.git(self.repo, "rev-parse", "HEAD") if head is None else head
        (dead / "HEAD").write_text(f"{commit}\n")
        return dead

    def _sibling_snapshot(self, dead):
        return {str(p.relative_to(dead)): p.read_bytes() if p.is_file() else None
                for p in dead.rglob("*")}

    def _branch_exists(self, branch):
        return self.git(self.repo, "rev-parse", "--verify", "--quiet",
                        f"refs/heads/{branch}", check=False).returncode == 0

    def test_missing_checkout_cleans_up_beside_an_unfinished_detached_sibling(self):
        when = time.time() - 35 * DAY
        modes = ("gone", "clean", "staged", "branch", "other-branch", "duplicate",
                 "nonempty-invalid", "with-index", "head-lock", "refs-nonempty",
                 "logs-extra", "same-name", "suffixed-name")
        if os.geteuid() != 0:
            modes = (*modes, "unreadable")
        for mode in modes:
            with self.subTest(mode=mode), patch.object(gc, "gc_due", return_value=True):
                directory, wt, state = self.checkout(
                    f"topic-{mode}", started_at=when, finished_at=when,
                    pid=99999999, launched_session=None)
                branch = state["branch"]
                admin = self.repo / ".git/worktrees" / wt.name
                dead = None
                try:
                    if mode in ("gone", "same-name"):
                        self.git(self.repo, "worktree", "remove", str(wt))
                        self.git(self.repo, "branch", "-D", branch)
                    else:
                        if mode == "staged":
                            (wt / "tracked.txt").write_text("only copy\n")
                            self.git(wt, "add", "tracked.txt")
                        shutil.rmtree(wt)
                    sibling_name = (wt.name if mode == "same-name"
                                    else f"{wt.name}1" if mode == "suffixed-name"
                                    else "old-scratch")
                    head = (f"ref: refs/heads/{branch}" if mode == "branch"
                            else "ref: refs/heads/main" if mode == "other-branch"
                            else None)
                    dead = self._unfinished_sibling(admin, name=sibling_name, head=head)
                    if mode == "duplicate":
                        (dead / "gitdir").write_bytes((admin / "gitdir").read_bytes())
                    elif mode == "nonempty-invalid":
                        (dead / "gitdir").write_bytes(b"\n")
                    elif mode == "with-index":
                        (dead / "index").write_bytes((admin / "index").read_bytes())
                    elif mode == "head-lock":
                        (dead / "HEAD.lock").write_bytes(b"")
                    elif mode == "refs-nonempty":
                        (dead / "refs" / "bisect").mkdir()
                    elif mode == "logs-extra":
                        (dead / "logs" / "refs").mkdir()
                    before = self._sibling_snapshot(dead)
                    if mode == "unreadable":
                        (dead / "gitdir").chmod(0o000)
                    removed = self._auto_gc()
                    if mode == "unreadable":
                        (dead / "gitdir").chmod(0o600)
                    self.assertTrue(dead.is_dir())
                    self.assertEqual(self._sibling_snapshot(dead), before)
                    if mode in ("gone", "clean"):
                        self.assertIn(str(directory), removed)
                        self.assertFalse(directory.exists())
                        self.assertFalse(admin.exists())
                        self.assertEqual(self._branch_exists(branch), mode == "clean")
                    else:
                        self.assertNotIn(str(directory), removed)
                        self.assertTrue(directory.is_dir())
                        if mode != "same-name":
                            self.assertTrue((admin / "index").is_file())
                            self.assertTrue(self._branch_exists(branch))
                        if mode == "staged":
                            self.assertEqual(
                                self.git(self.repo, f"--git-dir={admin}", "show", ":tracked.txt"),
                                "only copy")
                finally:
                    if dead is not None and (dead / "gitdir").exists():
                        (dead / "gitdir").chmod(0o600)
                    if dead is not None:
                        shutil.rmtree(dead, ignore_errors=True)
                    shutil.rmtree(admin, ignore_errors=True)
                    shutil.rmtree(directory, ignore_errors=True)
                    self.git(self.repo, "branch", "-D", branch, check=False)

    def test_missing_checkout_keeps_its_index_while_another_head_resolves_to_its_branch(self):
        other = self.root / "other"
        self.git(self.repo, "worktree", "add", "--detach", str(other))
        for mode in ("chain", "spacing", "main"):
            with self.subTest(mode=mode):
                directory, wt, state = self.checkout(f"fix-{mode}")
                ref = f"refs/heads/{state['branch']}"
                admin = self.repo / ".git/worktrees" / wt.name
                shutil.rmtree(wt)
                sibling = self.repo if mode == "main" else other
                if mode == "spacing":
                    (admin.with_name(other.name) / "HEAD").write_text(f"ref:{ref}\n")
                else:
                    self.git(sibling, "symbolic-ref", "refs/heads/alias", ref)
                    self.git(sibling, "symbolic-ref", "HEAD", "refs/heads/alias")
                self.assertEqual(self.git(sibling, "symbolic-ref", "HEAD"), ref)
                self.assertIsNone(worktrees.stop_checkout(
                    state, lambda _: None, run_dir=directory, missing_only=True))
                self.assertTrue((admin / "index").is_file())
                self.assertTrue(self._branch_exists(state["branch"]))
                self.git(sibling, "symbolic-ref", "HEAD", "refs/heads/main")
                self.assertTrue(worktrees.stop_checkout(
                    state, self.fail, run_dir=directory, missing_only=True))
                self.assertFalse(admin.exists())
                self.assertFalse(self._branch_exists(state["branch"]))

    def test_detached_sibling_holding_branch_operation_blocks_missing_checkout_cleanup(self):
        for op in ("rebase", "bisect"):
            with self.subTest(op=op):
                directory, wt, state = self.checkout(f"op-{op}")
                branch = state["branch"]
                other = self.root / f"other-{op}"
                sibling = self.repo / ".git/worktrees" / other.name
                try:
                    self.git(self.repo, "worktree", "remove", str(wt))
                    self.git(self.repo, "worktree", "add", "-q", str(other), branch)
                    for _ in range(2):
                        self.git(other, "commit", "-qm", "change", "--allow-empty")
                    if op == "rebase":
                        self.git(other, "rebase", "--exec", "false", "HEAD~", check=False)
                        self.assertEqual((sibling / "rebase-merge/head-name").read_text().strip(),
                                         f"refs/heads/{branch}")
                    else:
                        self.git(other, "bisect", "start", "HEAD", "HEAD~2")
                        self.assertEqual((sibling / "BISECT_START").read_text().strip(), branch)
                    (sibling / "index").unlink()
                    (sibling / "gitdir").write_bytes(b"")
                    self.assertIsNone(worktrees.stop_checkout(
                        state, lambda _: None, run_dir=directory, missing_only=True))
                    self.assertTrue(self._branch_exists(branch))
                    self.git(other, "read-tree", "HEAD")
                    resume = self.git(other, op, "--continue" if op == "rebase" else "reset",
                                      check=False)
                    self.assertEqual(resume.returncode, 0, resume.stderr)
                finally:
                    shutil.rmtree(other, ignore_errors=True)
                    shutil.rmtree(sibling, ignore_errors=True)
                    shutil.rmtree(directory, ignore_errors=True)
                    self.git(self.repo, "branch", "-D", branch, check=False)

    def test_unfinished_sibling_becoming_competing_during_index_check_blocks_cleanup(self):
        when = time.time() - 35 * DAY
        tool = gitcall.tool_run
        for _ in range(2):
            self.git(self.repo, "commit", "-qm", "change", "--allow-empty")
        for change in ("backlink", "branch", "index", "bisect", "rebase", "alias"):
            with self.subTest(change=change), patch.object(gc, "gc_due", return_value=True):
                directory, wt, state = self.checkout(
                    f"race-{change}", started_at=when, finished_at=when,
                    pid=99999999, launched_session=None)
                branch = state["branch"]
                admin = self.repo / ".git/worktrees" / wt.name
                other = self.root / f"other-{change}"
                backup = self.root / f"backup-{change}"
                dead = None
                try:
                    shutil.rmtree(wt)
                    if change in ("bisect", "rebase", "alias"):
                        self.git(self.repo, "worktree", "add", "--force", "-q", str(other), branch)
                        sibling = admin.with_name(other.name)
                        if change == "bisect":
                            self.git(other, "bisect", "start", "HEAD", "HEAD~2")
                        elif change == "rebase":
                            self.git(other, "rebase", "--exec", "false", "HEAD~", check=False)
                        else:
                            self.git(other, "symbolic-ref", "refs/heads/alias",
                                     f"refs/heads/{branch}")
                            self.git(other, "symbolic-ref", "HEAD", "refs/heads/alias")
                        sibling.rename(backup)
                        dead = self._unfinished_sibling(admin, name=other.name)
                    else:
                        dead = self._unfinished_sibling(admin)
                    compared = []

                    def during(cmd, **kw):
                        result = tool(cmd, **kw)
                        if "diff-index" in cmd and not compared:
                            self.assertEqual(result[0], 0)
                            compared.append(change)
                            if change == "backlink":
                                (dead / "gitdir").write_bytes((admin / "gitdir").read_bytes())
                            elif change == "branch":
                                (dead / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
                            elif change == "index":
                                (dead / "index").write_bytes((admin / "index").read_bytes())
                            else:
                                (dead / "index.lock").unlink()
                                (dead / "locked").unlink()
                                shutil.copytree(backup, dead, dirs_exist_ok=True)
                        return result

                    with patch.object(gitcall, "tool_run", during):
                        removed = self._auto_gc()
                    self.assertEqual(compared, [change])
                    self.assertNotIn(str(directory), removed)
                    self.assertTrue(directory.is_dir())
                    self.assertTrue((admin / "index").is_file())
                    self.assertTrue(self._branch_exists(branch))
                finally:
                    shutil.rmtree(other, ignore_errors=True)
                    shutil.rmtree(backup, ignore_errors=True)
                    if dead is not None:
                        shutil.rmtree(dead, ignore_errors=True)
                    shutil.rmtree(admin, ignore_errors=True)
                    shutil.rmtree(directory, ignore_errors=True)
                    self.git(self.repo, "symbolic-ref", "-d", "refs/heads/alias", check=False)
                    self.git(self.repo, "branch", "-D", branch, check=False)


class BlockedOwnPr(OwnPr):
    def test_blocked_own_pr_fixer_saves_work_at_handback(self):
        def blocked(lp):
            (lp.wt / "fence.txt").write_text("fixer work\n")
            (lp.wt / "new.txt").write_text("new work\n")
            raise turns.Blocked("Cannot fix this PR", "## Blocked\n\nCannot fix this PR")

        self.fix = blocked
        state = self.review(["FAIL"])
        wt = Path(state["worktree"])
        state["handed_back"] = True
        record.save_state(self.run_dir, state)
        worktrees.settle_run(state, self.run_dir)
        self.assertEqual(state["state"], "blocked")
        self.assertFalse(wt.exists())
        self.assertEqual(self.git("show", f"{state['branch']}:fence.txt"), "fixer work")
        self.assertEqual(self.git("show", f"{state['branch']}:new.txt"), "new work")
        self.assertEqual(self.remote_head(), self.heads[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
