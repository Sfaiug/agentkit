"""A Claude continuation can follow ak's hard link after the source login disappears."""

import shutil
import unittest

from test_subscription_move_history import CONVERSATION
from test_subscription_removed_history import ClaudeMove
from agentkit.harness import claude


class MoveKept(ClaudeMove):
    def retain(self):
        link = claude.kept(CONVERSATION)
        link.parent.mkdir(exist_ok=True)
        link.hardlink_to(self.source)
        self.addCleanup(lambda: self.assertTrue(link.exists()))
        return link

    def test_retained_file_must_match_even_with_identical_contents(self):
        link = self.retain()
        self.source.unlink()
        self.seat._put("claude", "second")
        self.kept(continuing=True)
        self.target.unlink()
        self.target.hardlink_to(link)
        self.resumed(continuing=True)

    def leave_usual_copy(self):
        shutil.rmtree(self.source.parents[2])
        self.seat._put("claude", "default")
        self.target.hardlink_to(self.seat._entry("claude", "default"))

    def test_retained_file_outranks_the_usual_copy(self):
        link = self.retain()
        self.leave_usual_copy()
        self.kept(continuing=True)
        self.target.unlink()
        self.target.hardlink_to(link)
        self.resumed(continuing=True)

    def test_usual_login_cannot_stand_in_for_a_removed_source_directory(self):
        self.leave_usual_copy()
        self.kept(continuing=True)

    def test_destination_alone_suffices_only_between_turns(self):
        self.source.unlink()
        self.seat._put("claude", "second")
        self.kept(continuing=True)
        self.resumed()

    def test_retained_history_prevents_a_fresh_launch(self):
        self.retain()
        self.source.unlink()
        self.kept()

    def test_live_source_outranks_stale_link_even_after_cleanup(self):
        self.retain()
        self.source.unlink()
        self.seat._put("claude", "pro")
        self.target.hardlink_to(self.source)
        with self.seat._in_rulebook(self.source.unlink):
            self.resumed(continuing=True)

    def test_shared_projects_resume_without_a_retained_link(self):
        self.target.parent.rmdir()
        projects = self.target.parents[1]
        projects.rmdir()
        projects.symlink_to(self.source.parents[1])
        self.resumed(continuing=True)


if __name__ == "__main__":
    unittest.main()
