"""A project view names the files another branch actually changes from its fork."""

from functools import partial
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import orch
from fixtures.akbin import Home, LOG
from fixtures.akseat import Seat
from fixtures.gitrig import Rig


def partial_clone(source, repo, *args):
    source.origin("config", "uploadpack.allowFilter", "true")
    source.git("clone", "-q", *args, source.bare.as_uri(), str(repo))
    return partial(source.git, "-C", str(repo))


def objects(git, commit):
    return git("rev-list", "--objects", "--missing=print", "--no-walk", commit).split()


def git_dated(home, where, stamp, *args):
    done = home.run("git", "-C", str(where), *args,
                    env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    assert done.code == 0, f"git {' '.join(args)}: {done.err}"
    return done.out.strip()


def commit_dated(home, where, stamp, files, message):
    for rel, text in files.items():
        path = where / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git_dated(home, where, stamp, "add", "-A")
    git_dated(home, where, stamp, "commit", "-q", "-m", message)
    return git_dated(home, where, stamp, "rev-parse", "HEAD")


def build_crisscross(home, name, first):
    base_files = {f: "base\n" for f in (
        "from_a.py", "from_b.py", "revert_a.py", "revert_b.py",
        "main_only.py", "shared.py", "local.py", "staged_del.py")}
    rig = Rig(home, name, files=base_files)
    root = rig.head()
    work = home.path / f".agentkit/wt/{name}-{first}"
    rig.git("worktree", "add", "-q", "-b", "worker", str(work), root)
    stamps = ("2026-01-01T00:01:00Z", "2026-01-01T00:02:00Z")
    order = (("main", "worker") if first == "main" else ("worker", "main"))
    commits = {}
    for side, stamp in zip(order, stamps):
        if side == "main":
            commits["a"] = commit_dated(
                home, rig.path, stamp, {"from_a.py": "a\n", "revert_a.py": "a\n"}, "side a")
        else:
            commits["b"] = commit_dated(
                home, work, stamp, {"from_b.py": "b\n", "revert_b.py": "b\n"}, "side b")
    git_dated(home, rig.path, "2026-01-01T00:03:00Z", "merge", "-q", "--no-edit", commits["b"])
    base = commit_dated(home, rig.path, "2026-01-01T00:04:00Z",
                        {"main_only.py": "m\n", "shared.py": "same\n"}, "main after merge")
    git_dated(home, work, "2026-01-01T00:03:00Z", "merge", "-q", "--no-edit", commits["a"])
    head = commit_dated(home, work, "2026-01-01T00:04:00Z",
                        {"worker.py": "w\n", "shared.py": "same\n"}, "worker after merge")
    rig.git("push", "-q", "origin", "main", "worker")
    return rig, work, base, head, commits["a"], commits["b"]


class ProjectPaths(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        Seat(home, "fix-api", cwd=home.path, alive=False)

    def project(self, repo, tree, base_sha, *, env=None, cwd=None, **recorded):
        self.home.write(".agentkit/runs/build/run.json", {
            "state": "running", "launched_session": "builder", "repo": str(repo),
            "worktree": str(tree), "base_sha": base_sha, **recorded})
        done = self.home.ak("orch", "project", "fix-api", repo.name, env=env, cwd=cwd)
        self.assertEqual(done.code, 0, done.err)
        return [line for line in done.out.splitlines() if line.startswith("    changing:")]

    def test_divergent_branch_names_only_its_own_changes_from_the_fork(self):
        repo = Rig(self.home, "acme", files={
            "main_only.py": "v0\n", "shared.py": "v0\n", "old.py": "v0\n",
            "staged.py": "v0\n", "dirty.py": "v0\n", "kept.py": "v0\n"})
        fork = repo.head()
        work = self.home.path / ".agentkit/wt/build"
        repo.git("worktree", "add", "-q", "-b", "worker", str(work), fork)
        base = repo.commit({"main_only.py": "main\n", "main_new.py": "m\n", "shared.py": "same\n"})
        (work / "shared.py").write_text("same\n")
        (work / "branch.py").write_text("work\n")
        repo.git("-C", str(work), "mv", "old.py", "moved.py")
        repo.git("-C", str(work), "add", "-A")
        repo.git("-C", str(work), "commit", "-qm", "worker")
        (work / "staged.py").write_text("staged\n")
        repo.git("-C", str(work), "add", "staged.py")
        (work / "dirty.py").write_text("wip\n")
        (work / "untracked.tmp").write_text("ignore\n")
        self.assertEqual(
            self.project(repo.path, work, base),
            ["    changing: branch.py, dirty.py, moved.py, old.py, shared.py, staged.py"])

    def caught_up(self, name, how):
        """A worker forked at A that took in the target's B, the target then moved on to C."""
        rig = Rig(self.home, name)
        a = rig.commit({name: "a\n" for name in ("own.py", "staged.py", "dirty.py", "kept.py")})
        work = self.home.path / f".agentkit/wt/{name}"
        rig.git("worktree", "add", "-q", "-b", "worker", str(work), a)
        git = partial(rig.git, "-C", str(work))
        (work / "own.py").write_text("worker\n")
        git("commit", "-qam", "worker")
        own = git("rev-parse", "HEAD")
        b = rig.commit({"inherited.py": "b\n", "staged.py": "b\n", "dirty.py": "b\n"})
        git(*how, "origin/main")
        rig.commit({"later.py": "c\n", "own.py": "c\n"})
        git("push", "-q", "origin", "worker")
        return rig, work, git, a, b, own

    def test_a_worktree_caught_up_to_the_target_before_its_receipt(self):
        for how, target in ((("merge", "-q", "--no-edit"), "origin/main"),
                            (("rebase", "-q"), "main")):
            with self.subTest(how[0]):
                rig, work, git, a, _, _ = self.caught_up(f"acme-{how[0]}", how)
                changing = partial(self.project, rig.path, work, a, base="origin/main",
                                   target=target)
                self.assertEqual(changing(), ["    changing: own.py"])
                (work / "staged.py").write_text("a\n")
                git("add", "staged.py")
                (work / "dirty.py").write_text("a\n")
                self.assertEqual(changing(), ["    changing: dirty.py, own.py, staged.py"])

    def test_without_one_newer_fork_the_recorded_base_is_compared(self):
        rig, work, git, a, b, own = self.caught_up("acme", ("merge", "-q", "--no-edit"))
        from_a = ["    changing: dirty.py, inherited.py, own.py, staged.py"]
        tree = rig.git("rev-parse", f"{b}^{{tree}}")
        for ref, parents in (("divergent", [f"{a}^"]), ("ambiguous", [own, b])):
            tip = rig.git("commit-tree", tree, "-m", ref,
                          *(arg for parent in parents for arg in ("-p", parent)))
            rig.git("update-ref", f"refs/remotes/origin/{ref}", tip)
        # The target `origin/main` is main, not the branch of origin's literally named that.
        rig.git("update-ref", "refs/remotes/origin/origin/main", b)
        rig.git("symbolic-ref", "refs/remotes/origin/alias", "refs/remotes/origin/main")
        # A fetch of origin's HEAD stores the default branch's commit here, with no alias to see.
        rig.git("update-ref", "--no-deref", "refs/remotes/origin/HEAD", b)
        # Git finds this branch when asked for the missing remote-tracking ref as a revision.
        rig.git("update-ref", "refs/heads/refs/remotes/origin/gone", b)
        oversized = "x" * os.sysconf("SC_ARG_MAX")
        for base, target in (
                ("origin/main", "release"), ("origin/main", None), ("main", "main"),
                (None, None), ("origin/origin/main", "origin/main"), ("origin/HEAD", "HEAD"),
                ("origin/alias", "alias"), ("origin/main~0", "main~0"), ("origin/mai[n]", "mai[n]"),
                ("origin/ma\0in", "ma\0in"), (f"origin/{oversized}", oversized),
                ("origin/gone", "gone"), ("origin/divergent", "divergent"),
                ("origin/ambiguous", "ambiguous")):
            with self.subTest(base=str(base)[:30], target=str(target)[:30]):
                self.assertEqual(self.project(rig.path, work, a, base=base, target=target), from_a)
        with self.subTest("abbreviated recorded base"):
            self.assertEqual(
                self.project(rig.path, work, a[:12], base="origin/main", target="main"), from_a)

        with self.subTest("absent tree"):
            repo = self.home.path / "code/partial"
            clone = partial_clone(rig, repo, "--filter=tree:0", "-b", "worker")
            clone("cat-file", "-p", f"{a}^{{tree}}")
            upload = self.home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
            clone("config", "remote.origin.uploadpack", shlex.quote(str(upload)))
            self.assertEqual(self.project(repo, repo, a, base="origin/main", target="main"), from_a)
            self.assertEqual(self.home.calls("upload-pack"), [])
            self.assertEqual(objects(clone, b), [b, "?" + tree])

        state = {"worktree": str(work), "base_sha": a, "base": "origin/main", "target": "main"}
        communicate = subprocess.Popen.communicate
        for question in ("for-each-ref", "--is-ancestor"):
            calls = []

            def timeout_at(proc, **kw):
                calls.append(proc.args)
                if question in proc.args:
                    raise subprocess.TimeoutExpired(proc.args, kw["timeout"])
                return communicate(proc, **kw)

            with (self.subTest("timeout", question=question),
                  patch.object(subprocess.Popen, "communicate", timeout_at)):
                self.assertEqual(orch.changed_files(state, self.home.path), [])
                self.assertIn(question, calls[-1])

        with self.subTest("a name Git cannot be given by its supervising parent"):
            self.addCleanup(signal.signal, signal.SIGCHLD,
                            signal.signal(signal.SIGCHLD, signal.SIG_IGN))
            state.update(base="origin/ma\0in", target="ma\0in")
            self.assertEqual(sorted(orch.changed_files(state, self.home.path)),
                             ["dirty.py", "inherited.py", "own.py", "staged.py"])

    def test_empty_successful_diff_is_final(self):
        repo = Rig(self.home, "acme", files={"main_only.py": "v0\n"})
        fork = repo.head()
        work = self.home.path / ".agentkit/wt/build"
        repo.git("worktree", "add", "-q", "-b", "worker", str(work), fork)
        base = repo.commit({"main_only.py": "main\n"})
        self.assertEqual(self.project(repo.path, work, base), [])

    def test_crisscross_excludes_inherited_paths_and_shows_local_reverts(self):
        first_seen = set()
        for first in ("main", "worker"):
            with self.subTest(first=first):
                rig, work, base, _, a, b = build_crisscross(self.home, f"acme-{first}", first)
                bases = rig.git("-C", str(work), "merge-base", "--all", base, "HEAD").split()
                self.assertEqual(set(bases), {a, b})
                first_seen.add(bases[0])
                (work / "local.py").write_text("dirty\n")
                (work / "revert_a.py").write_text("base\n")
                (work / "revert_b.py").write_text("base\n")
                rig.git("-C", str(work), "rm", "-q", "staged_del.py")
                self.assertEqual(
                    self.project(rig.path, work, base),
                    ["    changing: local.py, revert_a.py, revert_b.py, shared.py, "
                     "staged_del.py, worker.py"])
        self.assertEqual(len(first_seen), 2)

    def test_crisscross_missing_required_tree_takes_recorded_base_fallback(self):
        source, _, base, head, a, b = build_crisscross(self.home, "source", "main")
        a_tree = source.git("rev-parse", f"{a}^{{tree}}")
        b_tree = source.git("rev-parse", f"{b}^{{tree}}")
        base_tree = source.git("rev-parse", f"{base}^{{tree}}")
        head_tree = source.git("rev-parse", f"{head}^{{tree}}")

        with self.subTest("missing merge-base tree"):
            repo = self.home.path / "code/acme-mb"
            git = partial_clone(source, repo, "--filter=tree:0", "-b", "worker")
            git("cat-file", "-p", base_tree)
            git("cat-file", "-p", b_tree)
            upload = self.home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
            git("config", "remote.origin.uploadpack", shlex.quote(str(upload)))
            self.assertEqual(objects(git, a), [a, "?" + a_tree])
            self.assertEqual(self.project(repo, repo, base),
                             ["    changing: main_only.py, worker.py"])
            self.assertEqual(self.home.calls("upload-pack"), [])
            self.assertEqual(objects(git, a), [a, "?" + a_tree])

        with self.subTest("missing HEAD tree"):
            repo = self.home.path / "code/acme-head"
            git = partial_clone(source, repo, "--filter=tree:0", "-b", "main")
            git("cat-file", "-p", a_tree)
            git("cat-file", "-p", b_tree)
            git("checkout", "-q", "--detach", "HEAD~1")
            git("update-ref", "--no-deref", "HEAD", head)
            (repo / "local.py").write_text("dirty\n")
            upload = self.home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
            git("config", "remote.origin.uploadpack", shlex.quote(str(upload)))
            self.assertEqual(set(git("merge-base", "--all", base, "HEAD").split()), {a, b})
            self.assertEqual(objects(git, head), [head, "?" + head_tree])
            self.assertEqual(self.project(repo, repo, base),
                             ["    changing: local.py, main_only.py, shared.py"])
            self.assertEqual(self.home.calls("upload-pack"), [])
            self.assertEqual(objects(git, head), [head, "?" + head_tree])

    def test_no_fork_falls_back_to_recorded_base_then_head_but_not_past_a_filter_error(self):
        repo = Rig(self.home, "acme", files={"app.py": "one\n", "other.py": "one\n"})
        base = repo.head()
        work = self.home.path / ".agentkit/wt/orphan"
        repo.git("worktree", "add", "-q", "--detach", str(work))
        repo.git("-C", str(work), "checkout", "-q", "--orphan", "orphan")
        repo.git("-C", str(work), "rm", "-rfq", ".")
        (work / "orphan.py").write_text("new\n")
        repo.git("-C", str(work), "add", "orphan.py")
        repo.git("-C", str(work), "commit", "-qm", "unrelated")
        self.assertEqual(
            self.project(repo.path, work, base),
            ["    changing: .keep, AGENTS.md, app.py, orphan.py, other.py"])

        (work / "orphan.py").write_text("edited\n")
        self.assertEqual(self.project(repo.path, work, "0" * 40), ["    changing: orphan.py"])

        repo.commit({".gitattributes": "*.txt filter=broken\n", "doc.txt": "one\n"})
        fork = repo.head()
        fwork = self.home.path / ".agentkit/wt/filter"
        repo.git("worktree", "add", "-q", "-b", "fbranch", str(fwork), fork)
        fbase = repo.commit({"app.py": "two\n"})
        repo.git("-C", str(fwork), "config", "filter.broken.clean", "false")
        repo.git("-C", str(fwork), "config", "filter.broken.required", "true")
        (fwork / "doc.txt").write_text("changed\n")
        self.assertEqual(self.project(repo.path, fwork, fbase), ["    changing: doc.txt"])

    def test_timeout_stops_immediately_without_falling_back(self):
        repo = Rig(self.home, "acme", files={"app.py": "one\n"})
        base = repo.head()
        (repo.path / "app.py").write_text("two\n")
        state = {"worktree": str(repo.path), "base_sha": base}

        calls = []

        def timeout_first(proc, **kw):
            argv = proc.args
            calls.append(argv)
            raise subprocess.TimeoutExpired(argv, kw.get("timeout", 0))

        with patch.object(subprocess.Popen, "communicate", timeout_first):
            self.assertEqual(orch.changed_files(state, self.home.path), [])
        self.assertEqual(len(calls), 1)

        calls.clear()
        communicate = subprocess.Popen.communicate
        now = iter([0.0, 1.0, 1.0, 11.0])

        def record_run(proc, **kw):
            calls.append((proc.args, kw.get("timeout")))
            return communicate(proc, **kw)

        with (patch.object(orch.time, "monotonic", side_effect=now),
              patch.object(subprocess.Popen, "communicate", record_run)):
            self.assertEqual(orch.changed_files(state, self.home.path), [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], 9.0)

    def test_in_flight_changes_belong_to_the_run_with_another_checkout_in_the_environment(self):
        past = 1_600_000_000
        repo = Rig(self.home, "acme", files={
            "committed.txt": "committed-v0\n", "edit.txt": "v0\n", "keep.txt": "v0\n",
            "other.txt": "v0\n", ".gitattributes": "keep.txt filter=check\n"})
        fork = repo.head()
        work = self.home.path / ".agentkit/wt/build"
        sibling = self.home.path / ".agentkit/wt/sibling"
        repo.git("worktree", "add", "-q", "-b", "worker", str(work), fork)
        repo.git("worktree", "add", "-q", "-b", "sibling", str(sibling), fork)
        (work / "committed.txt").write_text("v1\n")
        repo.git("-C", str(work), "commit", "-qam", "work")

        def settle(tree):
            for name in filter(None, repo.git("-C", str(tree), "ls-files", "-z").split("\0")):
                os.utime(tree / name, (past, past))
            repo.git("-C", str(tree), "update-index", "-q", "--refresh")

        def index_state(tree):
            gitdir = Path(repo.git("-C", str(tree), "rev-parse", "--absolute-git-dir"))
            return {p.name: (p.stat().st_ino, p.read_bytes(), p.stat().st_mtime_ns)
                    for p in gitdir.iterdir() if p.name.startswith("index")}

        settle(work)
        settle(sibling)
        (work / "stage.txt").write_text("v1\n")
        repo.git("-C", str(work), "add", "stage.txt")
        (work / "edit.txt").write_text("v1\n")
        os.utime(work / "keep.txt", (past + 60, past + 60))
        (sibling / "other.txt").write_text("sibling\n")
        os.utime(sibling / "keep.txt", (past + 60, past + 60))

        sib_gitdir = Path(repo.git("-C", str(sibling), "rev-parse", "--absolute-git-dir"))
        sibling_env = {
            "GIT_DIR": str(sib_gitdir),
            "GIT_INDEX_FILE": str(sib_gitdir / "index"),
            "GIT_WORK_TREE": str(sibling),
        }
        local_env = {
            **sibling_env,
            "GIT_COMMON_DIR": str(sib_gitdir),
            "GIT_IMPLICIT_WORK_TREE": "1",
            "GIT_PREFIX": "sub/",
            "GIT_OBJECT_DIRECTORY": str(self.home.path / "empty-objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.home.path / "empty-objects"),
            "GIT_CONFIG": str(self.home.path / "missing-config"),
            "GIT_GRAFT_FILE": str(sibling / "missing-graft"),
            "GIT_SHALLOW_FILE": str(sibling / "missing-shallow"),
            "GIT_QUARANTINE_PATH": str(self.home.path / "empty-objects"),
        }
        expected = ["    changing: committed.txt, edit.txt, stage.txt"]
        before = (index_state(work), index_state(sibling))
        missing = self.home.path / "missing-index"

        cases = [
            ("sibling checkout", sibling_env),
            ("all repo-local selectors", local_env),
            ("work tree alone", {"GIT_WORK_TREE": str(sibling)}),
            ("wrong index", {"GIT_INDEX_FILE": str(sib_gitdir / "index")}),
            ("missing index", {"GIT_INDEX_FILE": str(missing)}),
        ]
        for label, env in cases:
            with self.subTest(label):
                self.assertEqual(self.project(repo.path, work, fork, env=env, cwd=sibling),
                                 expected)
                self.assertEqual((index_state(work), index_state(sibling)), before)
        self.assertFalse(missing.exists())

        with self.subTest("caller env intact"), \
                patch.dict(os.environ, {**self.home.env, **local_env}, clear=True):
            saved = dict(os.environ)
            self.assertEqual(
                sorted(orch.changed_files({"worktree": str(work), "base_sha": fork},
                                          self.home.path)),
                ["committed.txt", "edit.txt", "stage.txt"])
            self.assertEqual(dict(os.environ), saved)
            self.assertEqual((index_state(work), index_state(sibling)), before)

        with self.subTest("caller controls and clean filter"):
            repo.git("replace", fork, repo.git("-C", str(work), "rev-parse", "HEAD"))
            self.assertEqual(
                self.project(repo.path, work, fork, env=local_env, cwd=sibling),
                ["    changing: edit.txt, stage.txt"])
            self.assertEqual(
                self.project(repo.path, work, fork,
                             env={**local_env, "GIT_NO_REPLACE_OBJECTS": "1"}, cwd=sibling),
                expected)
            repo.git("replace", "-d", fork)
            self.assertEqual((index_state(work), index_state(sibling)), before)

            # An ordinary checkout lets a clean filter run Git in another directory
            # only when changed_files clears selectors rather than exporting new pins.
            (repo.path / "keep.txt").write_text("SMUDGED:v0\n")
            self.home.fake(
                "clean-check",
                "#!/bin/sh\n"
                'test -z "${GIT_DIR-}${GIT_WORK_TREE-}${GIT_INDEX_FILE-}" || exit 1\n'
                'test "${CUSTOM_KEEP-}" = "yes" || exit 1\n'
                f'test "$(git -C {shlex.quote(str(sibling))} rev-parse --show-toplevel)" '
                f'= {shlex.quote(str(sibling.resolve()))} || exit 1\n'
                "exec sed 's/^SMUDGED://'\n",
            )
            controls = {
                **local_env,
                "CUSTOM_KEEP": "yes",
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "filter.check.clean",
                "GIT_CONFIG_VALUE_0": "clean-check",
                "GIT_CONFIG_KEY_1": "filter.check.required",
                "GIT_CONFIG_VALUE_1": "true",
            }
            self.assertEqual(self.project(repo.path, repo.path, fork, env=controls, cwd=sibling),
                             [])
            self.assertEqual((index_state(work), index_state(sibling)), before)


if __name__ == "__main__":
    unittest.main()
