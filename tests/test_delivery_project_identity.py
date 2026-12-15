"""A check serves an open line on its own checkout or a linked worktree."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import config, gitcall, plan

SEAT = "fix-api"
CHECK = "test -f api.txt"


def line(what, project, check=CHECK):
    return plan.compose(what, f"check: `{check}`", project, "2026-12-03 09:00", None)


class ProjectIdentity(LiveRuns):
    def write(self, *lines):
        config.plan_path(SEAT).write_text("\n".join(lines) + "\n")
        return [plan.link(plan.LINE.match(text)) for text in lines]

    def test_clones_with_one_name_root_and_origin_are_distinct(self):
        first, second = (self.root / owner / "acme" for owner in ("one", "two"))
        for clone in (first, second):
            self.git(self.root, "clone", "-q", self.repo, clone)
        one, two = self.write(line("First", plan.named(first)), line("Second", plan.named(second)))
        self.assertEqual(plan.served_line(SEAT, [CHECK]), one)
        self.assertEqual(plan.served_line(SEAT, [CHECK], repo=second), two)
        self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=self.repo))
        self.assertEqual(plan.served_line(SEAT, [CHECK], repo=first, exclude={one}), one)
        docs = first.parent / "docs"
        (second.parent / "docs").mkdir()
        docs.symlink_to(second.parent / "docs")
        self.assertEqual(plan.served_line(SEAT, [CHECK], repo=docs / ".." / "acme"), two)

    def test_first_free_then_first_taken_across_linked_worktrees(self):
        linked = self.root / "linked"
        self.git(self.repo, "worktree", "add", "-q", "--detach", linked)
        one, two = self.write(line("First", plan.named(self.repo)), line("Second", plan.named(linked)))
        commands = [CHECK + "  # once"]
        self.assertEqual(plan.served_line(SEAT, commands, repo=linked), one)
        self.assertEqual(plan.served_line(SEAT, commands, repo=self.repo, exclude={one}), two)
        self.assertEqual(plan.served_line(SEAT, commands, repo=linked, exclude={one, two}), one)

    def test_bare_labels_only_stand_in_for_checks_without_a_known_project(self):
        other = "test -f web.txt"
        clone = self.root / "acme-C#"
        self.git(self.root, "clone", "-q", self.repo, clone)
        old, here, web = self.write(line("Old", "acme"), line("Here", plan.named(self.repo)),
                                    line("Web", clone.name, other))
        self.assertEqual(plan.served_line(SEAT, [CHECK]), old)
        self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo, exclude={here}), here)
        self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=clone))
        self.assertEqual(plan.served_line(SEAT, [CHECK, other], repo=clone), web)

    def test_a_damaged_nested_clone_cannot_borrow_its_parents_root(self):
        nested = self.repo / "nested"
        self.git(self.repo, "clone", "-q", self.repo, nested)
        old = line("Legacy", self.repo.name)
        recorded = line("Nested", plan.named(nested))
        legacy, _ = self.write(old, recorded)
        self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=self.repo))
        (nested / ".git" / "HEAD").unlink()
        for lines in ((old, recorded), (recorded, old)):
            self.write(*lines)
            self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo), legacy)

    def test_home_with_a_root_is_a_checkout_even_without_a_slash(self):
        clone = self.root / "~acme"
        self.git(self.root, "clone", "-q", self.repo, clone)
        with patch.dict(os.environ, HOME=str(self.repo)):
            home, = self.write(line("Home", f"~#{self.base}"))
            self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo), home)
            self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=clone))
            self.write(line("Stale", "~#000000000000"))
            self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=clone))
            for label in (clone.name, "~acme#42", "~acme-C#-examples"):
                with self.subTest(label=label):
                    legacy, = self.write(line("Legacy", label))
                    self.assertEqual(plan.served_line(SEAT, [CHECK], repo=clone), legacy)

    def test_a_failed_comparison_does_not_make_a_known_project_unknown(self):
        clone = self.root / "clone"
        self.git(self.root, "clone", "-q", self.repo, clone)
        other = "test -f web.txt"
        _, _, here = self.write(line("Legacy", "acme"), line("Other", plan.named(clone)),
                                line("Here", plan.named(self.repo), other))
        common = gitcall.common_dir

        def read(repo, **kwargs):
            if repo == self.repo:
                raise gitcall.Stopped("git rev-parse timed out")
            return common(repo, **kwargs)

        with patch.object(gitcall, "common_dir", read):
            self.assertEqual(plan.served_line(SEAT, [CHECK, other], repo=self.repo), here)

    def test_a_broken_path_or_wrong_root_never_matches_by_command(self):
        loop = self.root / "loop"
        loop.symlink_to(loop)
        broken = line("Loop", f"{loop}#{self.base}")
        stale = line("Stale", f"{self.repo}#000000000000")
        moved = self.root / "moved"         # a worktree whose repository went, its path not UTF-8
        moved.mkdir()
        (moved / ".git").write_bytes(b"gitdir: ../caf\xe9/.git/worktrees/acme\n")
        self.write(broken, stale, line("Moved", f"{moved}#{self.base}"))
        self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=self.repo))
        project = plan.named(self.repo)
        valid = line("Here", project)
        _, _, here = self.write(broken, stale, valid)
        self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo), here)
        self.write(valid, broken)
        with patch.object(plan, "place", wraps=plan.place) as place:
            self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo), here)
            place.assert_called_once_with(SEAT, project)

    def test_a_partial_clone_cannot_fetch_the_missing_root_to_match(self):
        partial = self.root / "partial"
        self.git(self.root, "init", "-q", partial)
        self.git(partial, "remote", "add", "origin", self.repo)
        self.git(partial, "config", "remote.origin.promisor", "true")
        self.write(line("Absent", f"{partial}#{self.base}"))
        self.assertIsNone(plan.served_line(SEAT, [CHECK], repo=partial))

    def test_an_unreadable_git_directory_does_not_hide_the_match(self):
        clone = self.root / "clone"
        self.git(self.root, "clone", "-q", self.repo, clone)
        _, here = self.write(line("Other", plan.named(clone)), line("Here", plan.named(self.repo)))
        common = gitcall.common_dir

        def read(repo, **kwargs):
            if repo == clone:
                raise error
            return common(repo, **kwargs)

        for error in (PermissionError, RuntimeError, config.Error):
            with self.subTest(error=error), patch.object(gitcall, "common_dir", read):
                self.assertEqual(plan.served_line(SEAT, [CHECK], repo=self.repo), here)


if __name__ == "__main__":
    unittest.main()
