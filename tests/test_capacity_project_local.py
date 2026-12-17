"""A project view leaves promised history at origin, while a project's filters can fetch."""

from functools import partial
import shlex
import shutil
import unittest

from fixtures.akbin import Home, LOG
from fixtures.akseat import Seat
from fixtures.gitrig import Rig


def partial_clone(source, repo, *args):
    source.origin("config", "uploadpack.allowFilter", "true")
    source.git("clone", "-q", *args, source.bare.as_uri(), str(repo))
    return partial(source.git, "-C", str(repo))


def objects(git, base):
    return git("rev-list", "--objects", "--missing=print", "--no-walk", base).split()


class ProjectLocal(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        Seat(home, "fix-api", cwd=home.path, alive=False)

    def project(self, repo, tree, base):
        home = self.home
        home.write(".agentkit/runs/build/run.json", {
            "state": "running", "launched_session": "builder", "repo": str(repo),
            "worktree": str(tree), "base_sha": base})
        done = home.ak("orch", "project", "fix-api", repo.name)
        self.assertEqual(done.code, 0, done.err)
        return [line for line in done.out.splitlines() if line.startswith("    changing:")]

    def test_missing_base_tree_stays_missing_until_the_project_fetches_it(self):
        home = self.home
        source = Rig(home, "source", files={"app.py": "one\n"})
        base = source.head()
        tree = source.git("rev-parse", "HEAD^{tree}")
        source.commit({"added.py": "new\n"})
        repo = home.path / "code/acme"
        work = home.path / ".agentkit/wt/build"
        git = partial_clone(source, repo, "--filter=tree:0")
        git("worktree", "add", "-q", "--detach", str(work))
        (work / "app.py").write_text("edited\n")
        upload = home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
        git("config", "remote.origin.uploadpack", shlex.quote(str(upload)))
        self.assertEqual(objects(git, base), [base, "?" + tree])
        paths = self.project(repo, work, base)
        self.assertEqual(home.calls("upload-pack"), [])
        self.assertEqual(objects(git, base), [base, "?" + tree])
        self.assertEqual(paths, ["    changing: app.py"])

        git("cat-file", "-p", tree)
        self.assertIn(tree, objects(git, base))
        calls = home.calls("upload-pack")
        self.assertTrue(calls)
        self.assertEqual(self.project(repo, work, base),
                         ["    changing: added.py, app.py"])
        self.assertEqual(home.calls("upload-pack"), calls)

    def test_worktree_diff_can_read_promised_gitmodules_for_a_changed_submodule(self):
        home = self.home
        lib = Rig(home, "library", files={"lib.txt": "one\n"})
        source = Rig(home, "source", files={"app.txt": "one\n"})
        source.git("-c", "protocol.file.allow=always", "submodule", "add", "-q",
                   lib.bare.as_uri(), "modules/lib")
        base = source.commit({}, "add submodule")
        lib.commit({"lib.txt": "two\n"})
        source.git("-C", "modules/lib", "pull", "-q", "--ff-only")
        source.commit({}, "update submodule")
        repo = home.path / "code/acme"
        git = partial_clone(source, repo, "--no-checkout", "--filter=blob:none")
        git("sparse-checkout", "set", "--no-cone", "/app.txt", "/modules/")
        git("checkout", "-q", "main")
        git("clone", "-q", lib.bare.as_uri(), "modules/lib")
        (repo / "app.txt").write_text("edited\n")
        modules = git("rev-parse", "HEAD:.gitmodules")
        self.assertFalse((repo / ".gitmodules").exists())
        self.assertIn("?" + modules, objects(git, base))
        self.assertEqual(self.project(repo, repo, base), ["    changing: app.txt, modules/lib"])

    def test_only_the_worktree_diff_queries_the_filesystem_monitor(self):
        home = self.home
        repo = Rig(home, "acme", files={"app.txt": "one\n"})
        (repo.path / "app.txt").write_text("edited\n")
        monitor = home.refuse("watch-files", LOG + r"printf 'clock\000/\000'")
        repo.git("config", "core.fsmonitor", shlex.quote(str(monitor)))
        repo.git("config", "core.fsmonitorHookVersion", "2")
        self.assertEqual(self.project(repo.path, repo.path, repo.head()), ["    changing: app.txt"])
        self.assertEqual(len(home.calls("watch-files")), 1)

    def test_required_clean_filter_can_fetch_and_read_a_partial_sibling(self):
        home = self.home
        rules = Rig(home, "rules", files={"prefix": "old-\n"})
        partial_clone(rules, home.path / "cache", "--no-checkout", "--filter=blob:none")
        rules.commit({"prefix": "new-\n"})
        repo = Rig(home, "acme", files={".gitattributes": "*.txt filter=normalize\n",
                                        "same.txt": "one\n", "edit.txt": "two\n"})
        clean = home.fake("normalize", """#!/bin/sh
set -e
git -C "$HOME/cache" fetch -q origin
prefix=$(git -C "$HOME/cache" show origin/main:prefix)
echo "$prefix" >> "$HOME/seen"
sed "s/^$prefix//"
""")
        repo.git("config", "filter.normalize.clean", shlex.quote(str(clean)))
        repo.git("config", "filter.normalize.required", "true")
        (repo.path / "same.txt").write_text("new-one\n")
        (repo.path / "edit.txt").write_text("new-three\n")
        paths = self.project(repo.path, repo.path, repo.head())
        self.assertIn("new-", (home.path / "seen").read_text().splitlines())
        self.assertEqual(paths, ["    changing: edit.txt"])


class EarlierGit(ProjectLocal):
    def setUp(self):
        super().setUp()
        # Exercise the fallback even on Git that understands GIT_NO_LAZY_FETCH.
        git = shutil.which("git", path=self.home.env["PATH"])
        self.home.fake("git", f'#!/bin/sh\nunset GIT_NO_LAZY_FETCH\nexec {shlex.quote(git)} "$@"\n')


if __name__ == "__main__":
    unittest.main()
