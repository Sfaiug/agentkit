"""A checkout whose branch is kept goes only once the branch holds what is in it.

Each case is work Git's ordinary listing of the checkout does not show, or shows only by name.
"""

import subprocess
import unittest
from unittest.mock import patch

import test_checkout_removal_keeps_work as removal
from test_checkout_removal_keeps_work import config, record, worktrees


class LosesNothing(unittest.TestCase):
    setUp = removal.CheckoutRemoval.setUp
    git = removal.CheckoutRemoval.git
    checkout = removal.CheckoutRemoval.checkout

    def remove(self, state):
        lines = []
        gone = worktrees.stop_checkout(state, lines.append, keep_branch=True)
        return gone, "\n".join(lines)

    def assert_kept(self, directory, wt, state, why):
        gone, said = self.remove(state)
        self.assertIs(gone, False, said)
        self.assertIn(why, said)
        self.assertTrue(wt.is_dir())
        self.assertTrue(record.read_state(directory)["checkout_kept"])

    def assert_goes(self, wt, state):
        gone, said = self.remove(state)
        self.assertIs(gone, True, said)
        self.assertFalse(wt.exists())

    def show(self, state, path):
        return self.git(self.repo, "show", f"{state['branch']}:{path}")

    def nested(self, folder, commit=True):
        """A repository of its own, made over what the folder holds already."""
        folder.mkdir(exist_ok=True)
        self.git(folder, "init", "-q")
        if commit:
            self.commit_only_here(folder)

    def commit_only_here(self, folder):
        self.git(folder, "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost",
                 "commit", "-q", "--allow-empty", "-m", "Only here")

    def declare(self, cleanup):
        (self.repo / "AGENTS.md").write_text(f"---\ncleanup: {cleanup}\n---\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "Declare", "--allow-empty")

    def test_what_the_cleanup_line_wrote_is_on_the_branch(self):
        for name, end in (("done", "true"), ("failed", "exit 3"), ("killed", "kill -9 $$"),
                          ("unlisted", "git rm -q --cached tracked.txt")):
            with self.subTest(name):
                self.declare(f"printf late > late.txt; rm tracked.txt; {end}")
                directory, wt, state = self.checkout(name)
                (wt / "early.txt").write_text("early")
                (wt / "deleted.txt").unlink()
                self.assert_goes(wt, state)
                self.assertEqual((self.show(state, "early.txt"), self.show(state, "late.txt")),
                                 ("early", "late"))
                files = self.git(self.repo, "ls-tree", "--name-only", state["branch"]).splitlines()
                self.assertIn("tracked.txt", files)         # the cleanup's deletion is no work
                self.assertNotIn("deleted.txt", files)      # the run's is

    def test_a_cleanup_line_that_leaves_work_no_commit_takes_keeps_the_checkout(self):
        self.declare("echo ran >> ../ran; rm tracked.txt; git init -q inner; echo draft > inner/draft")
        directory, wt, state = self.checkout()
        self.assert_kept(directory, wt, state, "inner/ is a repository of its own")
        (wt / "inner" / "draft").rename(wt / "draft")
        subprocess.run(["rm", "-rf", str(wt / "inner")], check=True)
        self.assertEqual((wt / "tracked.txt").read_text(), "base\n")
        (wt / "deleted.txt").unlink()                   # by the run, going on in the kept checkout
        self.assert_goes(wt, state)
        self.assertEqual(self.git(self.repo, "ls-tree", "--name-only", state["branch"]).splitlines(),
                         ["AGENTS.md", "draft", "tracked.txt"])
        self.assertEqual(self.show(state, "draft"), "draft")
        self.assertEqual((config.WT / "ran").read_text(), "ran\n")

    def test_a_removal_cut_short_in_the_cleanup_line_keeps_the_branch_files(self):
        self.declare("rm tracked.txt")
        directory, wt, state = self.checkout()
        line = worktrees._run_cleanup_line

        def cut_short(*args, **kw):
            line(*args, **kw)
            raise KeyboardInterrupt

        with patch.object(worktrees, "_run_cleanup_line", cut_short), \
                self.assertRaises(KeyboardInterrupt):
            self.remove(state)
        self.assert_goes(wt, state)
        self.assertEqual(self.show(state, "tracked.txt"), "base")

    def test_a_branch_file_git_cannot_bring_back_keeps_the_checkout(self):
        self.declare("rm tracked.txt; mkdir tracked.txt; echo late > tracked.txt/late")
        directory, wt, state = self.checkout()
        for _ in range(2):                              # a second removal is no way around it
            self.assert_kept(directory, wt, state, "could not bring back tracked.txt")
        (wt / "tracked.txt").rename(wt / "moved")
        self.assert_goes(wt, state)
        self.assertEqual((self.show(state, "tracked.txt"), self.show(state, "moved/late")),
                         ("base", "late"))

    def test_an_unfinished_cherry_pick_or_revert_keeps_its_steps(self):
        for how in ("cherry-pick", "revert"):
            for steps in (1, 2):
                with self.subTest(how, steps=steps):
                    directory, wt, state = self.checkout(f"{how}-{steps}")
                    for text in ("one\n", "two\n", "three\n"):
                        (wt / "tracked.txt").write_text(text)
                        self.git(wt, "commit", "-qam", text.strip())
                    picks = ["HEAD~1", "HEAD~2"][:steps]
                    self.assertNotEqual(self.git(wt, how, *picks, check=False).returncode, 0)
                    # resolved to what HEAD holds: nothing differs, and the rest is still to do
                    self.git(wt, "checkout", "-q", "HEAD", "--", "tracked.txt")
                    self.assertEqual(self.git(wt, "status", "--porcelain"), "")
                    self.assert_kept(directory, wt, state, "a git operation is unfinished")
                    self.git(wt, how, "--abort")
                    self.assert_goes(wt, state)

    def test_an_edit_an_index_flag_hides_keeps_the_checkout(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag):
                directory, wt, state = self.checkout(flag)
                self.git(wt, "update-index", f"--{flag}", "tracked.txt", "deleted.txt")
                (wt / "tracked.txt").write_text("only here\n")
                self.assertEqual(self.git(wt, "status", "--porcelain"), "")
                self.assert_kept(directory, wt, state, "an index flag hides the change to tracked.txt")
                self.assertEqual((wt / "tracked.txt").read_text(), "only here\n")
                (wt / "tracked.txt").write_text("base\n")       # a flag on an unchanged file is fine
                self.assert_goes(wt, state)

    def test_a_submodule_with_anything_in_it_keeps_the_checkout(self):
        library = self.root / "library"
        self.nested(library)
        self.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
                 str(library), "lib")
        self.git(self.repo, "commit", "-qm", "Library")
        directory, wt, state = self.checkout("draft")
        (wt / "lib" / "draft.txt").write_text("only here")
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")
        self.assert_kept(directory, wt, state, "a submodule has commits or files here")
        (wt / "lib" / "draft.txt").unlink()
        self.assert_goes(wt, state)                             # an empty folder holds nothing

        directory, wt, state = self.checkout("commit")
        self.git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
        self.commit_only_here(wt / "lib")
        self.git(wt, "commit", "-qam", "Use it")
        self.git(wt, "submodule", "deinit", "-q", "-f", "lib")
        self.assertEqual(list((wt / "lib").iterdir()), [])      # its commit is in modules/ alone
        self.assert_kept(directory, wt, state, "a submodule has commits or files here")

    def test_a_repository_made_over_a_draft_keeps_the_checkout(self):
        for name, commit, ignore in (("unborn", False, ""), ("committed", True, ""),
                                     ("excepted", True, "sandbox/*\n!sandbox/draft*\n")):
            with self.subTest(name):
                directory, wt, state = self.checkout(name)
                (wt / ".gitignore").write_text(ignore)
                (wt / "sandbox").mkdir()
                (wt / "sandbox" / "draft.txt").write_text("only here")
                self.nested(wt / "sandbox", commit)
                self.assert_kept(directory, wt, state, "sandbox/ is a repository of its own")
                self.assertEqual((wt / "sandbox" / "draft.txt").read_text(), "only here")

    def test_a_repository_made_over_tracked_files_keeps_the_checkout(self):
        (self.repo / "docs" / "api").mkdir(parents=True)
        (self.repo / "docs" / "api" / "guide.txt").write_text("guide\n")
        self.declare("true")
        directory, wt, state = self.checkout()
        self.nested(wt / "docs")
        self.assertEqual(self.git(wt, "status", "--porcelain"), "")
        self.assert_kept(directory, wt, state, "docs/ is a repository of its own")

    def test_a_repository_in_an_ignored_folder_keeps_the_checkout(self):
        for name, inner in (("package", "node_modules/pkg"), ("itself", "node_modules"),
                            ("cache", "cache/deep/pkg")):
            with self.subTest(name):
                directory, wt, state = self.checkout(name)
                (wt / ".gitignore").write_text("node_modules/\ncache/\n")
                (wt / inner).mkdir(parents=True)
                (wt / inner / "index.js").write_text("only here")
                self.nested(wt / inner)
                self.assert_kept(directory, wt, state, f"{inner}/ is a repository of its own")
                (wt / inner / ".git").rename(self.root / f"{name}.git")
                self.assert_goes(wt, state)                     # an ordinary cache holds nothing

    def test_a_draft_an_earlier_commit_took_by_name_alone_keeps_the_checkout(self):
        directory, wt, state = self.checkout()
        (wt / "sandbox").mkdir()
        (wt / "sandbox" / "draft.txt").write_text("only here")
        self.nested(wt / "sandbox")
        worktrees.gitcall.commit_leftovers(wt, lambda _: None, (), state)
        self.assertIn("160000 ", self.git(wt, "ls-tree", "HEAD"))
        self.assert_kept(directory, wt, state, "a submodule has commits or files here")

    def test_what_a_check_generated_goes_as_before(self):
        directory, wt, state = self.checkout(artifacts=["built/", "tracked.txt"])
        self.nested(wt / "built")
        (wt / ".ak-test-sandbox").mkdir()
        self.nested(wt / ".ak-test-sandbox" / "repo")
        self.git(wt, "update-index", "--assume-unchanged", "tracked.txt")
        (wt / "tracked.txt").write_text("generated\n")
        self.assert_goes(wt, state)


if __name__ == "__main__":
    unittest.main()
