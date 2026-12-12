"""A check belongs to the seat that passed it, even when its name changes hands."""

from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch, usage

OLD = "a" * 64 + "\n"
OWN = "b" * 64 + "\n"


class FreshSeatChecked(Sandbox):
    def setUp(self):
        super().setUp()
        self.checked = config.seat_file("checked", "acme")
        self.checked.write_text(OLD)
        self.stack.enter_context(patch.object(usage, "collect", return_value={}))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        self.stack.enter_context(patch.object(orch, "held_names", return_value=set()))
        self.stack.enter_context(patch.object(orch.shutil, "which", return_value="tmux"))
        self.stack.enter_context(patch.object(orch, "fresh_command", return_value=(["fake"], None)))
        self.stack.enter_context(patch.object(orch, "launch"))
        self.stack.enter_context(redirect_stdout(None))

    def test_only_a_real_start_drops_the_previous_check(self):
        other = config.seat_file("checked", "acme-2")
        other.write_text(OWN)
        orch.create(self.cfg, "acme", self.root, prompting=False, dry_run=True)
        self.assertEqual(self.checked.read_text(), OLD)
        orch.create(self.cfg, "acme", self.root, prompting=False)
        self.assertFalse(self.checked.exists())
        self.assertEqual(other.read_text(), OWN)

    def test_ensure_drops_the_check_only_for_a_new_seat(self):
        self.assertTrue(orch.ensure(self.cfg, "acme"))
        self.assertFalse(self.checked.exists())
        self.checked.write_text(OWN)
        self.assertTrue(orch.ensure(self.cfg, "acme", saved=True))
        self.assertEqual(self.checked.read_text(), OWN)

    def test_a_rename_carries_only_the_seats_own_check(self):
        config.save_session(self.cfg, "fix-api", "opus", ["opus"])
        config.rename_session("fix-api", "acme")
        self.assertFalse(self.checked.exists())
        self.checked.write_text(OWN)
        destination = config.seat_file("checked", "ship-api")
        destination.write_text(OLD)
        config.rename_session("acme", "ship-api")
        self.assertEqual(destination.read_text(), OWN)


if __name__ == "__main__":
    unittest.main()
