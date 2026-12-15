"""One average piece of costly files, identified in the tree the suite tested."""

import errno
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import gitcall
from agentkit.suite_maintenance import expensive


class CostlyFiles(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "acme"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "a").mkdir()
        for name in ("z", "B", "b", "c", "d", ":foo?.sh", "a/[t].js", "a/t.js", " café\u00a01 "):
            (self.repo / name).write_text(name)
        (self.repo / ":foo?.sh").chmod(0o755)
        (self.repo / "link").symlink_to("z")
        self.git("add", ".")
        self.tree = self.git("write-tree")

    def git(self, *args):
        return gitcall.git(self.repo, *args)

    def row(self, name, seconds):
        return name, self.git("rev-parse", f"{self.tree}:{name}"), seconds

    def test_same_spread_in_fewer_or_more_pieces_and_exact_name_breaks_ties(self):
        times = {"b": 3, "d": 2, "c": 2, "B": 3, "z": 4}
        first, second = self.row("z", 4), self.row("B", 3)
        with patch.object(gitcall, "git_bytes", wraps=gitcall.git_bytes) as lookup:
            self.assertEqual(expensive(self.repo, self.tree, (times, {}, 14, 2)), [first, second])
            lookup.assert_called_once()
            args = lookup.call_args.args
            self.assertCountEqual(args[args.index("--") + 1:], ["z", "B"])
        self.assertEqual(expensive(self.repo, self.tree, (times, {}, 14, 4)), [first])

    def test_repeats_count_only_towards_the_target_even_when_it_cannot_be_met(self):
        times = {"z": 4.5, "B": 2, "c": 1, "d": 0}
        rows = [self.row("z", 4.5), self.row("B", 2), self.row("c", 1)]
        for repeated, expected in ((5, rows[:2]), (20, rows)):
            report = times, {"b": (2, repeated)}, 7.5 + repeated, 2
            self.assertEqual(expensive(self.repo, self.tree, report), expected)

    def test_no_whole_file_to_look_up(self):
        skipped = ("", ".", "..", "/z", "./z", "a/../z", "a/./t.js", "a//t.js", "a/",
                   "z::case", "z#part", "a\0b", "b\n", "a\x7f", "b\x85", "d\udcff", "c\ufffd")
        times = {**dict.fromkeys(skipped, 1), "z": 0}
        with patch.object(gitcall, "git_bytes") as lookup:
            self.assertEqual(expensive(self.repo, self.tree, (times, {}, len(skipped), 2)), [])
            self.assertEqual(expensive(self.repo, self.tree, ({}, {"B": (2, 8)}, 8, 2)), [])
            lookup.assert_not_called()

    def test_literal_names_in_the_original_tree_despite_replacements_and_checkout_edits(self):
        times = {"a/[t].js": 5, ":foo?.sh": 4, " café\u00a01 ": 3}
        expected = [self.row(*item) for item in times.items()]
        (self.repo / "a/[t].js").write_text("staged")
        (self.repo / ":foo?.sh").unlink()
        self.git("add", "-A")
        self.git("replace", self.tree, self.git("write-tree"))
        index = self.repo / ".git/index"
        before = index.read_bytes()
        with patch.dict(os.environ, GIT_GLOB_PATHSPECS="1", GIT_NOGLOB_PATHSPECS="1",
                        GIT_ICASE_PATHSPECS="1", GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(expensive(self.repo, self.tree, (times, {"c": (2, 12)}, 24, 2)), expected)
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual((self.repo / "a/[t].js").read_text(), "staged")
        self.assertFalse((self.repo / ":foo?.sh").exists())

    def test_files_outside_the_prefix_do_not_replace_unusable_entries(self):
        commit = gitcall.git(self.repo, "commit-tree", self.tree, "-m", "init", env=gitcall.STAMP)
        self.git("update-index", "--add", "--cacheinfo", "160000", commit, "project")
        tree = self.git("write-tree")
        (self.repo / "new").touch()
        times = {"link": 8, "new": 7, "a": 6, "project": 5, "z": 4}
        self.assertEqual(expensive(self.repo, tree, (times, {"b": (2, 22)}, 52, 2)), [])

    def test_unavailable_evidence_never_fetches_the_tree(self):
        report = {"z": 2}, {}, 2, 2
        partial = self.root / "partial"
        self.git("init", "-q", str(partial))
        gitcall.git(partial, "remote", "add", "origin", str(self.repo))
        gitcall.git(partial, "config", "remote.origin.promisor", "true")
        self.assertIsNone(expensive(partial, self.tree, report))
        self.assertIsNone(expensive(self.repo, self.tree, None))
        for tree in (None, "HEAD", self.tree[:12], "--help"):
            self.assertIsNone(expensive(self.repo, tree, report))
        if len(self.tree) == 64:
            self.assertIsNone(expensive(self.repo, self.tree[:40], report))
        for failure in (gitcall.Stopped(), OSError(errno.E2BIG, "too many arguments")):
            with patch.object(gitcall, "git_bytes", side_effect=failure):
                self.assertIsNone(expensive(self.repo, self.tree, report))


if __name__ == "__main__":
    unittest.main()
