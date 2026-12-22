"""A live move off a removed Claude login must resume the file the old seat had."""

import unittest

import test_subscription_move_history as moves
from agentkit import orch


class ClaudeMove(unittest.TestCase):
    def setUp(self):
        self.seat = seat = moves.RemovedLoginMoveHistory()
        self.addCleanup(seat.doCleanups)
        seat.setUp()
        seat.prepare("claude", "opus", "anthropic", separate=True, history=("pro",))
        self.source = seat._entry("claude", "pro")
        self.target = seat._entry("claude", "second")
        self.target.parent.mkdir()

    def kept(self, **kwargs):
        with self.assertRaises(orch.Kept):
            self.seat._move(**kwargs)
        self.seat._assert_kept()
        self.assertFalse(self.seat.frozen)

    def resumed(self, **kwargs):
        self.assertEqual(self.seat._move(**kwargs), "resumed")
        self.seat._assert_launch("--resume")
        self.assertIn("AGENTKIT_ACCOUNT=second", self.seat.commands[0])
        self.assertNotIn("--session-id", self.seat.commands[0])
        self.assertFalse(self.seat.keys_off or self.seat.frozen)


class RemovedHistory(ClaudeMove):
    def test_same_id_and_contents_in_another_file(self):
        self.seat._put("claude", "second")
        self.kept()
        self.kept(continuing=True)

    def test_shared_directory(self):
        self.target.parent.rmdir()
        self.target.parent.symlink_to(self.source.parent)
        self.resumed()

    def test_adapter_shares_projects_with_a_new_login_during_preparation(self):
        self.seat.prepare("claude", "opus", "anthropic", source="default", history=("default",))
        self.assertFalse(self.target.parents[1].exists())
        self.resumed()
        self.assertTrue(self.target.samefile(self.seat._entry("claude", "default")))

    def shared_projects(self):
        usual = self.seat._entry("claude", "default")
        usual.parent.mkdir()
        usual.hardlink_to(self.source)
        self.target.parent.rmdir()
        projects = self.target.parents[1]
        projects.rmdir()
        projects.symlink_to(usual.parents[1])
        return projects

    def test_projects_link_removed_at_last_look(self):
        projects = self.shared_projects()

        def still(pane):
            self.assertTrue(self.source.samefile(self.target))
            projects.unlink()
            return True

        self.kept(still=still, continuing=True)
        self.assertFalse(projects.is_symlink())

    def test_broken_projects_link_cannot_use_the_default_copy(self):
        projects = self.shared_projects()

        def still(pane):
            projects.unlink()
            projects.symlink_to(self.seat.root / "gone")
            return True

        self.kept(still=still)

    def test_hard_link_survives_source_cleanup_and_append(self):
        self.target.hardlink_to(self.source)

        def cleanup():
            self.source.unlink()
            with self.target.open("a") as transcript:
                transcript.write('{"message":"more"}\n')

        with self.seat._in_rulebook(cleanup):
            self.resumed()

    def test_both_names_removed_and_target_recreated_during_preparation(self):
        self.target.hardlink_to(self.source)

        def replace():
            self.source.unlink()
            self.target.unlink()
            self.target.touch()

        with self.seat._in_rulebook(replace):
            self.kept(continuing=True)

    def test_replaced_at_last_look(self):
        self.target.hardlink_to(self.source)

        def still(pane):
            self.target.unlink()
            self.target.touch()
            return True

        self.kept(still=still)


if __name__ == "__main__":
    unittest.main()
