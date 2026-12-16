"""A project view leaves promised history at origin, while a project's filters can fetch."""

import shlex
import shutil
import unittest

from fixtures.akbin import Home, LOG
from fixtures.akseat import Seat
from fixtures.gitrig import Rig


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
        source.origin("config", "uploadpack.allowFilter", "true")
        base = source.head()
        tree = source.git("rev-parse", "HEAD^{tree}")
        source.commit({"added.py": "new\n"})
        repo = home.path / "code/acme"
        work = home.path / ".agentkit/wt/build"
        source.git("clone", "-q", "--filter=tree:0", source.bare.as_uri(), str(repo))

        def git(*args):
            return source.git("-C", str(repo), *args)

        def objects():
            return git("rev-list", "--objects", "--missing=print", "--no-walk", base).split()

        git("worktree", "add", "-q", "--detach", str(work))
        (work / "app.py").write_text("edited\n")
        upload = home.refuse("upload-pack", LOG + 'exec git-upload-pack "$@"\n')
        git("config", "remote.origin.uploadpack", shlex.quote(str(upload)))
        self.assertEqual(objects(), [base, "?" + tree])
        paths = self.project(repo, work, base)
        self.assertEqual(home.calls("upload-pack"), [])
        self.assertEqual(objects(), [base, "?" + tree])
        self.assertEqual(paths, [])

        git("cat-file", "-p", tree)
        self.assertIn(tree, objects())
        calls = home.calls("upload-pack")
        self.assertTrue(calls)
        self.assertEqual(self.project(repo, work, base),
                         ["    changing: added.py, app.py"])
        self.assertEqual(home.calls("upload-pack"), calls)

    def test_required_clean_filter_can_fetch_and_read_a_partial_sibling(self):
        home = self.home
        rules = Rig(home, "rules", files={"prefix": "old-\n"})
        rules.origin("config", "uploadpack.allowFilter", "true")
        rules.git("clone", "-q", "--filter=blob:none", "--no-checkout",
                  rules.bare.as_uri(), str(home.path / "cache"))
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
