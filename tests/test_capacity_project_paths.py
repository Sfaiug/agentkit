"""A project view names the files another branch actually changes from its fork."""

from functools import partial
from pathlib import Path
import shlex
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

    def project(self, repo, tree, base):
        self.home.write(".agentkit/runs/build/run.json", {
            "state": "running", "launched_session": "builder", "repo": str(repo),
            "worktree": str(tree), "base_sha": base})
        done = self.home.ak("orch", "project", "fix-api", repo.name)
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


if __name__ == "__main__":
    unittest.main()
