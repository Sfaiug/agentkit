"""Branch preparation in `make_worktree` stays inside the named checkout."""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, gc, gitcall, record, run


class _Prepared(Exception):
    """Stop a launch right after worktree preparation and receipt save."""


class DeliveryOwnWorktree(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="own-worktree-"))
        self.root = Path(tmp).resolve()
        self.stack = self.enterContext(ExitStack())
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        self.clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.clean.update({
            "HOME": str(self.root), config.SESSION_ENV: "", config.RUN_DIR_ENV: "",
            "AGENTKIT_RUN": "", "AK_PARENT_RUN": "", "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
            "AK_MAX_RUNS": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
        })
        self.stack.enter_context(patch.dict(os.environ, self.clean, clear=True))
        config.ensure_dirs()

        self.outer = self._init_repo(self.root / "outer", "outer")
        self.inner = self._init_repo(self.outer / "nested", "inner")

    def _git(self, cwd, *args):
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            env=self.clean, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def _init_repo(self, path, message):
        path.mkdir(parents=True, exist_ok=True)
        self._git(path, "init", "-q", "-b", "main")
        self._git(path, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                  "commit", "-q", "--allow-empty", "-m", message)
        return path

    def _snapshot(self, repo):
        return (self._git(repo, "for-each-ref"),
                self._git(repo, "worktree", "list", "--porcelain"))

    def _with_origin(self, repo, *extra_branches):
        origin = self.root / f"{repo.name}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)],
                       env=self.clean, check=True, capture_output=True)
        self._git(repo, "remote", "add", "origin", str(origin))
        self._git(repo, "push", "-q", "origin", "main")
        for branch in extra_branches:
            self._git(repo, "push", "-q", "origin", f"main:refs/heads/{branch}")
        return origin

    def test_moving_inner_metadata_before_branch_or_worktree_refuses_and_spares_parent(self):
        before = self._snapshot(self.outer)
        linked = self.outer / "linked"
        self._git(self.inner, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
        real_git, real_git_out = gitcall.git, gitcall.git_out

        for label, checkout, target, inherited in (
            ("before-inherited", self.inner, "before",
             {"GIT_DIR": str(self.outer / ".git"), "GIT_COMMON_DIR": str(self.outer / ".git")}),
            ("branch", self.inner, "branch", {}),
            ("branch-inherited", self.inner, "branch",
             {"GIT_DIR": str(self.outer / ".git"), "GIT_COMMON_DIR": str(self.outer / ".git")}),
            ("linked-branch", linked, "branch", {"GIT_DIR": str(self.outer / ".git")}),
            ("worktree-add", self.inner, "worktree", {}),
        ):
            with self.subTest(case=label):
                moved = self.root / f"moved-{label}"
                triggered = []

                def move_before_branch(repo, *args, **kw):
                    if target == "branch" and args[:1] == ("branch",) and not triggered:
                        triggered.append(True)
                        (checkout / ".git").rename(moved)
                    return real_git(repo, *args, **kw)

                def move_before_add(repo, *args, **kw):
                    if target == "worktree" and args[:2] == ("worktree", "add") and not triggered:
                        triggered.append(True)
                        (checkout / ".git").rename(moved)
                    return real_git_out(repo, *args, **kw)

                run_id = f"run-{label}"
                try:
                    if target == "before":
                        triggered.append(True)
                        (checkout / ".git").rename(moved)
                    with patch.dict(os.environ, inherited), \
                            patch.object(gitcall, "git", side_effect=move_before_branch), \
                            patch.object(gitcall, "git_out", side_effect=move_before_add):
                        with self.assertRaises(config.Error):
                            gitcall.make_worktree(checkout, run_id, "change", "HEAD")
                finally:
                    if moved.exists() and not (checkout / ".git").exists():
                        moved.rename(checkout / ".git")

                self.assertEqual(triggered, [True])
                self.assertEqual(self._snapshot(self.outer), before)
                self.assertFalse((config.WT / run_id).exists())
                if target != "worktree":
                    self.assertEqual(
                        self._git(self.inner, "branch", "--list", "ak/change*"), "")
                else:
                    # Branch creation ran in inner before the move; remove it for later cases.
                    self._git(self.inner, "branch", "-D", "ak/change")

    def test_inherited_git_dir_preserves_remote_rewrites_retained_names_and_linked_worktrees(self):
        self._git(self.outer, "branch", "ak/change-3")
        before = self._snapshot(self.outer)
        origin = self._with_origin(self.inner, "ak/change", "ak/linked")
        gone = self.root / "gone.git"
        self._git(self.inner, "remote", "set-url", "origin", str(gone))

        # Retained receipt reserves ak/change-2 for inner.
        saved = config.RUNS / "prior"
        saved.mkdir()
        record.save_state(saved, {"run_id": "prior", "state": "pass",
                                  "repo": str(self.inner), "branch": "ak/change-2"})

        inherited = {
            "GIT_DIR": str(self.outer / ".git"),
            "GIT_COMMON_DIR": str(self.outer / ".git"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.{origin}.insteadOf",
            "GIT_CONFIG_VALUE_0": str(gone),
        }
        with patch.dict(os.environ, inherited):
            wt, branch = gitcall.make_worktree(self.inner, "run-inner", "change", "HEAD")

        # ak/change is on origin (via URL rewrite), ak/change-2 is retained, outer's ak/change-3 is ignored.
        self.assertEqual(branch, "ak/change-3")
        self.assertEqual(self._git(wt, "rev-parse", "HEAD"), self._git(self.inner, "rev-parse", "HEAD"))
        self.assertNotEqual(self._git(wt, "rev-parse", "HEAD"), self._git(self.outer, "rev-parse", "HEAD"))
        self.assertFalse((self.inner / ".git/worktrees" / wt.name / "locked").exists())
        self.assertEqual(self._snapshot(self.outer), before)

        # Linked worktree with its own HEAD and GIT_CONFIG_PARAMETERS rewrite under inherited GIT_DIR.
        linked = self.root / "linked-own"
        self._git(self.inner, "worktree", "add", "-q", "--detach", str(linked), "HEAD")
        self._git(linked, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                  "commit", "-q", "--allow-empty", "-m", "linked-head")
        linked_head = self._git(linked, "rev-parse", "HEAD")

        with patch.dict(os.environ, {
            "GIT_DIR": str(self.outer / ".git"),
            "GIT_CONFIG_PARAMETERS": f"'url.{origin}.insteadOf={gone}'",
        }):
            wt2, branch2 = gitcall.make_worktree(linked, "run-linked", "linked", "HEAD")

        self.assertEqual(branch2, "ak/linked-2")
        self.assertEqual(self._git(wt2, "rev-parse", "HEAD"), linked_head)
        self.assertFalse((self.inner / ".git/worktrees" / wt2.name / "locked").exists())
        self.assertEqual(self._snapshot(self.outer), before)

    def test_object_store_overrides_and_timed_out_env_probe_stay_in_inner(self):
        before = self._snapshot(self.outer)
        pool = self.root / "pool"
        self._git(self.root, "clone", "-q", "--no-local", str(self.inner), str(pool))
        (pool / "item").write_text("borrowed\n")
        self._git(pool, "add", "item")
        self._git(pool, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                  "commit", "-qm", "borrowed")
        requested = self._git(pool, "rev-parse", "HEAD")

        for key in ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_OBJECT_DIRECTORY"):
            with self.subTest(override=key):
                env = {key: str(pool / ".git/objects"),
                       "GIT_DIR": str(self.outer / ".git"),
                       "GIT_COMMON_DIR": str(self.outer / ".git")}
                with patch.dict(os.environ, env):
                    wt, branch = gitcall.make_worktree(self.inner, key.lower(), key.lower(), requested)
                self.assertEqual(branch, f"ak/{key.lower()}")
                self.assertEqual((wt / "item").read_text(), "borrowed\n")
                self.assertEqual(self._snapshot(self.outer), before)

        self._with_origin(self.outer)
        self._with_origin(self.inner, "ak/change")
        before = self._snapshot(self.outer)
        own_refs = (self.inner / ".git/refs").stat()
        outer_refs = (self.outer / ".git/refs").stat()
        real_tool_run, real_flock = gitcall.tool_run, gitcall.fcntl.flock
        probes, locked = [], []

        def timed_out_probe(cmd, *args, **kwargs):
            if cmd == ["git", "rev-parse", "--local-env-vars"] and not probes:
                probes.append(cmd)
                return None, "", "timed out"
            return real_tool_run(cmd, *args, **kwargs)

        def record_lock(fd, op):
            target = os.fstat(fd if isinstance(fd, int) else fd.fileno())
            if os.path.samestat(target, own_refs):
                locked.append("inner")
            elif os.path.samestat(target, outer_refs):
                locked.append("outer")
            return real_flock(fd, op)

        env = {"GIT_DIR": str(self.outer / ".git"), "GIT_COMMON_DIR": str(self.outer / ".git")}
        with patch.dict(os.environ, env), \
                patch.object(gitcall, "tool_run", side_effect=timed_out_probe), \
                patch.object(gitcall.fcntl, "flock", side_effect=record_lock):
            wt, branch = gitcall.make_worktree(self.inner, "run-probe-timeout", "change", "HEAD")

        self.assertEqual(len(probes), 1)
        self.assertEqual(locked, ["inner"])
        self.assertEqual(branch, "ak/change-2")
        self.assertEqual(self._git(wt, "rev-parse", "HEAD"),
                         self._git(self.inner, "rev-parse", "HEAD"))
        self.assertEqual(self._snapshot(self.outer), before)

    def test_nested_launch_succeeds_only_in_the_named_checkout(self):
        before = self._snapshot(self.outer)
        (self.inner / "AGENTS.md").write_text("---\ntests: none\nhealth: none\n---\n")
        self._git(self.inner, "add", "AGENTS.md")
        self._git(self.inner, "-c", "user.name=Acme", "-c", "user.email=acme@example.test",
                  "commit", "-qm", "rules")
        self._with_origin(self.inner)
        run_dir = config.RUNS / "20261218-1616-fix-api"
        run_dir.mkdir()
        task = run_dir / "task.md"
        task.write_text(f"---\nrepo: {self.inner}\nbase: main\n---\n# Fix API\n\n"
                        "## Done when\n```bash\ntrue\n```\n")
        opts = {"--rounds": "1", "--no-worktree": False, "--no-merge": True,
                "--exec": None, "--review": None}

        with patch.object(gc, "disk_pressure", return_value=False), \
                patch.object(run, "launch_session", return_value=None), \
                patch.object(gitcall, "gh", side_effect=AssertionError("GitHub")), \
                patch.object(run, "exclude_junk", side_effect=_Prepared):
            with self.assertRaises(_Prepared):
                run.loop(config.load(), run_dir, task, opts, lambda _msg: None)

        state = record.read_state(run_dir)
        wt = Path(state["worktree"])
        self.assertEqual(state["repo"], str(self.inner))
        self.assertEqual(state["branch"], "ak/fix-api")
        self.assertEqual(self._git(wt, "branch", "--show-current"), "ak/fix-api")
        self.assertEqual(self._git(wt, "rev-parse", "HEAD"),
                         self._git(self.inner, "rev-parse", "HEAD"))
        self.assertFalse((self.inner / ".git/worktrees" / wt.name / "locked").exists())
        self.assertEqual(self._snapshot(self.outer), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
