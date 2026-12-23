"""The leftover sweep leaves run locks, dependency trees and Go build caches out of real commits.
Offline."""

import itertools
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gitcall, run

# What Go writes at a build cache's root, whatever GOCACHE names it.
GO_README = ("This directory holds cached build artifacts from the Go build system.\n"
             'Run "go clean -cache" if the directory is getting too large.\n')


class LeftoverJunk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-no-sandbox-commit-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": str(self.root),
                                      "GIT_CONFIG_GLOBAL": os.devnull,
                                      "GIT_CONFIG_NOSYSTEM": "1",
                                      "AK_RUN_DEPTH": "0", "AK_MAX_RUNS": "0"})
        env.start()
        self.addCleanup(env.stop)
        for key in ("AGENTKIT_RUN", "AK_PARENT_RUN", "AK_RUN_LOG"):
            os.environ.pop(key, None)

    def repo(self, parent=None):
        repo = Path(tempfile.mkdtemp(dir=parent or self.root))
        run.git(repo, "init", "-b", "main")
        run.git(repo, "config", "user.name", "fixture")
        run.git(repo, "config", "user.email", "fixture@localhost")
        (repo / "app.py").write_text("value = 1\n")
        run.git(repo, "add", ".")
        run.git(repo, "commit", "-m", "baseline")
        return repo

    def assert_swept(self, repo, junk, expected=("app.py",), artifacts=()):
        logs = []
        gitcall.commit_leftovers(repo, logs.append, set(artifacts), {"title": "fix api"})
        self.assertEqual(run.git(repo, "diff-tree", "--no-commit-id", "--name-only",
                                 "-r", "HEAD").splitlines(), sorted(expected))
        lines = [line for line in logs if "untracked sandbox files uncommitted" in line]
        self.assertEqual(lines, [f"left {len(junk)} untracked sandbox files uncommitted: "
                                 + ", ".join(sorted(junk)[:3])])

    def go_cache(self, repo, root):
        """The files of a Go build cache at `root`, laid out as Go lays one out."""
        names = [f"{root}3f/3f9a0c-a", f"{root}README", f"{root}trim.txt"]
        for name in names:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(GO_README if name.endswith("README") else "cached\n")
        return names

    def test_a_go_build_cache_stays_out_and_a_fifo_readme_never_holds_the_sweep(self):
        signal.alarm(60)                # a sweep waiting for the FIFO's writer fails, never hangs
        self.addCleanup(signal.alarm, 0)
        for ignored in (False, True):   # an ignored cache is still named as left out
            with self.subTest(ignored=ignored):
                repo = self.repo()
                if ignored:
                    (repo / ".git" / "info" / "exclude").write_text("tools/warm/\n")
                cache = self.go_cache(repo, "tools/warm/")
                os.mkfifo(repo / "tools" / "README")        # no writer ever opens it
                (repo / "app.py").write_text("value = 2\n")
                self.assert_swept(repo, cache)
                self.assertEqual((repo / cache[1]).read_text(), GO_README)

    def test_a_go_build_cache_at_the_checkout_root_stays_out(self):
        # GOCACHE may name the checkout itself
        repo = self.repo()
        before = run.git(repo, "rev-parse", "HEAD")
        cache = self.go_cache(repo, "")
        logs = []
        gitcall.commit_leftovers(repo, logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "rev-parse", "HEAD"), before)
        self.assertEqual(logs, ["left 3 untracked sandbox files uncommitted: " + ", ".join(cache)])

    def test_locks_and_dependency_trees_ignore_git_rules_and_staging(self):
        cases = [(name, "file") for name in ("recovery.lock", "delivery.lock")]
        cases += [(name, kind) for name in ("node_modules", "venv", ".venv")
                  for kind in ("directory", "symlink", "dangling")]
        for prefix in ("", "packages/acme/"):
            for name, kind in cases:
                for mode in ("untracked", "ignored", "negated", "staged", "tracked"):
                    with self.subTest(prefix=prefix, name=name, kind=kind, mode=mode):
                        repo = self.repo()
                        path = repo / prefix / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if kind in ("symlink", "dangling"):
                            target = self.root / "environment"
                            target.mkdir(exist_ok=True)
                            path.symlink_to(target if kind == "symlink" else target / "gone")
                        else:
                            if kind == "directory":
                                path = path / "lib" / "dependency.py"
                                path.parent.mkdir(parents=True)
                            path.write_text("junk\n")
                        relative = path.relative_to(repo).as_posix()
                        if mode == "tracked":
                            run.git(repo, "add", "--", relative)
                            run.git(repo, "commit", "-m", "existing junk")
                            if path.is_symlink():
                                path.unlink()
                                path.symlink_to(self.root / "other-environment")
                            else:
                                path.write_text("changed junk\n")
                        if mode in ("ignored", "negated", "staged"):
                            (repo / ".git" / "info" / "exclude").write_text(name + "\n")
                            pattern = (f"!{name}\n!{name}/**\n" if mode == "negated"
                                       else name + "\n")
                            (repo / ".gitignore").write_text(pattern)
                            run.git(repo, "add", ".gitignore")
                            run.git(repo, "commit", "-m", "ignore rules")
                        if mode == "staged":
                            run.git(repo, "add", "-f", "--", relative)
                        index = run.git(repo, "ls-files", "--stage", "--", relative)
                        (repo / "app.py").write_text("value = 2\n")
                        self.assert_swept(repo, [relative])
                        self.assertTrue(path.exists() or path.is_symlink())
                        self.assertEqual(run.git(repo, "ls-files", "--stage", "--", relative),
                                         "" if mode == "staged" else index)

    def test_untracked_dependency_symlink_is_not_readded(self):
        for name in ("node_modules", "venv", ".venv"):
            with self.subTest(name=name):
                repo = self.repo()
                (repo / name).symlink_to(self.root)
                run.git(repo, "add", name)
                run.git(repo, "commit", "-m", "existing environment link")
                run.git(repo, "rm", "--cached", name)
                (repo / "app.py").write_text("value = 2\n")
                self.assert_swept(repo, [name], ("app.py", name))
                self.assertEqual(run.git(repo, "ls-files", "--", name), "")
                self.assertEqual(run.git(repo, "diff", "--cached", "--name-status"), "")
                self.assertTrue((repo / name).is_symlink())

    def test_only_junk_makes_no_commit(self):
        repo = self.repo()
        before = run.git(repo, "rev-parse", "HEAD")
        for name in ("recovery.lock", "delivery.lock"):
            (repo / name).write_text("")
        (repo / "venv").symlink_to(self.root)
        logs = []
        gitcall.commit_leftovers(repo, logs.append, set(), {"title": "fix api"})
        self.assertEqual(run.git(repo, "rev-parse", "HEAD"), before)
        self.assertEqual(logs, ["left 3 untracked sandbox files uncommitted: "
                                "delivery.lock, recovery.lock, venv"])

    def test_the_leftover_commit_carries_the_runs_title(self):
        # a lone commit's headline becomes its squash merge's subject on the target
        repo = self.repo()
        (repo / "app.py").write_text("value = 2\n")
        gitcall.commit_leftovers(repo, [].append, set(), {"title": "Fix the API's rounding"})
        self.assertEqual(run.git(repo, "log", "-1", "--format=%s"), "Fix the API's rounding")

    def test_only_the_workers_checkout_is_committed(self):
        # what an inherited variable or the worker's own core.worktree names is another
        # repository, and so is the enclosing checkout git finds once the worker's .git is
        # gone, even under a name with a colon, which splits a GIT_CEILING_DIRECTORIES; a git
        # that never lists the variables it keeps for one repository changes none of that
        reads = (("rev-parse", "HEAD"), ("ls-files", "--stage"), ("diff",))

        def unanswered(cmd, timeout, run_capped=gitcall.run_capped, **kw):
            if cmd[1:] == ["rev-parse", "--local-env-vars"]:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return run_capped(cmd, timeout, **kw)
        for how, asked in itertools.product(
                ("GIT_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                 "core.worktree", "gone"), (gitcall.run_capped, unanswered)):
            with self.subTest(how=how, asked=asked.__name__):
                outer = self.repo(tempfile.mkdtemp(prefix="build:", dir=self.root))
                child = self.repo(outer)
                for checkout, value in ((outer, 2), (child, 3)):
                    (checkout / "app.py").write_text(f"value = {value}\n")
                # held in the outer store already, the worker's edit is never written to its own
                run.git(outer, "hash-object", "-w", "--", str(child / "app.py"))
                untouched = [run.git(outer, *args) for args in reads]
                objects = str(outer / ".git" / "objects")
                inherited = {"GIT_DIR": {how: str(outer / ".git"), "GIT_WORK_TREE": str(outer)},
                             "GIT_OBJECT_DIRECTORY": {how: objects},
                             # quoted, as git splits this list on colons too
                             "GIT_ALTERNATE_OBJECT_DIRECTORIES": {how: f'"{objects}"'}}.get(how, {})
                if how == "core.worktree":
                    run.git(child, "config", how, str(outer))
                if how == "gone":
                    shutil.rmtree(child / ".git")
                with patch.dict(os.environ, inherited), patch.object(gitcall, "run_capped", asked):
                    gitcall.commit_leftovers(child, [].append, set(), {"title": "fix api"})
                self.assertEqual([run.git(outer, *args) for args in reads], untouched)
                if how != "gone":
                    self.assertEqual(run.git(child, "show", "HEAD:app.py"), "value = 3")
                    # nothing of another work tree in its own index either; named, as its
                    # core.worktree names the outer one
                    self.assertEqual(run.git(child, f"--work-tree={child}", "status",
                                             "--porcelain"), "")

    def test_enclosing_git_directory_stays_untouched(self):
        # a worker whose .git names the enclosing checkout's, even where that is a link to its
        # storage or a copy of its .git file naming storage kept apart, would commit onto that
        # checkout's branch and index, whatever core.worktree a move left stale in that
        # storage; a nested clone, its storage kept apart as `git init --separate-git-dir`
        # keeps it, and a linked worktree registered inside have git directories of their
        # own, and commit their own edits
        shared = ("gitdir", "linked storage", "copied file")
        cases = [*((layout, moved) for layout in shared for moved in (False, True)),
                 ("clone", False), ("separate", False), ("worktree", False)]
        for layout, moved in cases:
            with self.subTest(layout=layout, moved=moved):
                parent = self.repo()
                storage = Path(tempfile.mkdtemp(dir=self.root)) / "storage.git"
                child = parent / "child"
                if layout == "linked storage":
                    (parent / ".git").rename(storage)
                    (parent / ".git").symlink_to(storage)
                if layout == "copied file":
                    run.git(parent, "init", "--separate-git-dir", str(storage))
                    child.mkdir()
                    shutil.copyfile(parent / ".git", child / ".git")
                if layout in ("gitdir", "linked storage"):
                    child.mkdir()
                    (child / ".git").write_text("gitdir: ../.git\n")
                if layout in ("clone", "separate"):
                    child = self.repo(parent)
                if layout == "separate":
                    (child / ".git").rename(storage)
                    (child / ".git").write_text(f"gitdir: {storage}\n")
                if layout == "worktree":
                    run.git(parent, "worktree", "add", "-q", "-b", "child", str(child))
                (child / "app.py").write_text("value = 3\n")
                index = Path(run.git(parent, "rev-parse", "--absolute-git-dir"), "index")
                head = (f"--work-tree={parent}", "rev-parse", "HEAD")
                untouched = (run.git(parent, *head), index.read_bytes())
                if moved:     # relative, as git refuses a missing one only then
                    run.git(parent, "config", "core.worktree", "../moved")
                logs = []
                gitcall.commit_leftovers(child, logs.append, set(), {"title": "fix api"})
                self.assertEqual((run.git(parent, *head), index.read_bytes()), untouched)
                if layout in shared:
                    self.assertEqual([line.split(":")[0] for line in logs],
                                     ["WARN could not commit the executor's uncommitted changes"])
                else:
                    self.assertEqual(run.git(child, "show", "HEAD:app.py"), "value = 3")

    def test_separate_git_dir_with_explicit_owner(self):
        # a copy of a checkout whose separate storage names it in core.worktree, absolute or
        # relative to that storage, would rewrite the original's HEAD and index, whatever an
        # inherited variable names; the original, a link to it and a linked worktree of the
        # storage are its own checkouts, and commit their own edits
        for worktree in ("absolute", "relative"):
            with self.subTest(worktree=worktree):
                original, base = self.repo(), Path(tempfile.mkdtemp(dir=self.root))
                storage = base / "storage.git"
                run.git(original, "init", "--separate-git-dir", str(storage))
                run.git(original, "config", "core.worktree", str(original)
                        if worktree == "absolute" else os.path.relpath(original, storage))
                copy = Path(shutil.copytree(original, base / "copy"))
                (base / "alias").symlink_to(original)
                run.git(original, "worktree", "add", "-q", "-b", "side", str(base / "linked"))
                (copy / "app.py").write_text("value = 3\n")
                untouched = (run.git(original, "rev-parse", "HEAD"), (storage / "index").read_bytes())
                # a read of the owner that never answered decides nothing: no write follows it
                answer = gitcall._git_stdout
                for stopped in (("--show-toplevel", copy), ("--absolute-git-dir", original)):
                    def read(repo, *args, env=None, stopped=stopped):
                        if (args[-1], env["GIT_DIR"]) == (stopped[0], str(stopped[1] / ".git")):
                            raise gitcall.Stopped("git rev-parse ran out of time")
                        return answer(repo, *args, env=env)
                    with patch.object(gitcall, "_git_stdout", read), \
                            self.assertRaises(gitcall.Stopped):
                        gitcall.commit_leftovers(copy, [].append, set(), {"title": "fix api"})
                # nor does a later ask for git's own variables that never answered: the
                # inherited object directory it would keep refuses the owner reads
                asked = []

                def ask_once(cmd, *args, run_capped=gitcall.run_capped, **kw):
                    if cmd[1:] == ["rev-parse", "--local-env-vars"]:
                        asked.append(cmd)
                        if len(asked) > 1:
                            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
                    return run_capped(cmd, *args, **kw)
                logs = []
                with patch.dict(os.environ, {"GIT_WORK_TREE": str(copy),
                                             "GIT_OBJECT_DIRECTORY": ".git/objects"}), \
                        patch.object(gitcall, "run_capped", ask_once):
                    gitcall.commit_leftovers(copy, logs.append, set(), {"title": "fix api"})
                self.assertEqual((run.git(original, "rev-parse", "HEAD"),
                                  (storage / "index").read_bytes()), untouched)
                self.assertEqual([line.split(":")[0] for line in logs],
                                 ["WARN could not commit the executor's uncommitted changes"])
                for value, checkout in enumerate((original, base / "alias", base / "linked"), 4):
                    (checkout / "app.py").write_text(f"value = {value}\n")
                    gitcall.commit_leftovers(checkout, [].append, set(), {"title": "fix api"})
                    self.assertEqual(run.git(checkout, "show", "HEAD:app.py"), f"value = {value}")
                    self.assertEqual(run.git(checkout, "status", "--porcelain"), "")

    def test_copied_link_cannot_commit_into_registered_worktree(self):
        # a copied or hardlinked .git file names the registered checkout's git directory too: its
        # gitdir record, absolute or relative to it, tells them apart, by any path to the checkout
        main = self.repo()
        for record in ("absolute", "relative"):
            with self.subTest(record=record):
                wt, copied, linked, alias = (self.root / f"{record}-{name}"
                                             for name in ("wt", "copied", "linked", "alias"))
                run.git(main, "worktree", "add", "-q", "-b", record, str(wt))
                own = gitcall.git_dir(wt)
                if record == "relative":
                    (own / "gitdir").write_text(os.path.relpath(wt / ".git", own) + "\n")
                shutil.copytree(wt, copied)
                linked.mkdir()
                os.link(wt / ".git", linked / ".git")
                untouched = run.git(wt, "rev-parse", "HEAD"), (own / "index").read_bytes()
                for copy in (copied, linked):
                    (copy / "app.py").write_text("value = 2\n")
                    logs = []
                    gitcall.commit_leftovers(copy, logs.append, set(), {"title": "fix api"})
                    self.assertEqual((run.git(wt, "rev-parse", "HEAD"),
                                      (own / "index").read_bytes()), untouched)
                    self.assertEqual([line.split(":")[0] for line in logs],
                                     ["WARN could not commit the executor's uncommitted changes"])
                alias.symlink_to(wt)
                (wt / "app.py").write_text("value = 3\n")
                gitcall.commit_leftovers(alias, [].append, set(), {"title": "fix api"})
                self.assertEqual(run.git(wt, "show", "HEAD:app.py"), "value = 3")

    def test_git_refusals_and_the_callers_config_still_hold(self):
        # only git's own discovery refuses a checkout of dubious ownership, and a caller's
        # config (here a pre-commit hook that rejects) is the caller's, not a checkout's
        hook = self.root / "hooks" / "pre-commit"
        hook.parent.mkdir()
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        for inherited in ({"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"},
                          {"GIT_CONFIG_PARAMETERS": f"'core.hooksPath={hook.parent}'"},
                          {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
                           "GIT_CONFIG_VALUE_0": str(hook.parent)}):
            with self.subTest(inherited=inherited):
                repo = self.repo()
                (repo / "app.py").write_text("value = 2\n")
                before = run.git(repo, "rev-parse", "HEAD")
                with patch.dict(os.environ, inherited):
                    gitcall.commit_leftovers(repo, [].append, set(), {"title": "fix api"})
                self.assertEqual(run.git(repo, "rev-parse", "HEAD"), before)

    def test_other_work_commits_and_artifacts_stay_out(self):
        repo = self.repo()
        (repo / "app.py").unlink()
        files = ("feature.py", "package-lock.json", "poetry.lock", "recovery.lock.txt",
                 "src/venv.py", "venv-template/keep", "src/.ak-test-keep/note.txt")
        for name in files:
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("real work\n")
        (repo / "source-link").symlink_to("src")
        (repo / "generated.txt").write_text("done-when artifact\n")
        (repo / "delivery.lock").write_text("")
        run.git(repo, "add", "feature.py")
        self.assert_swept(repo, ["delivery.lock"], ("app.py", "source-link", *files),
                          artifacts=("generated.txt",))
        self.assertEqual(run.git(repo, "ls-files", "--", "generated.txt"), "")


if __name__ == "__main__":
    unittest.main()
