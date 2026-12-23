"""A removed login gets no more turns while the seat waits for a safe move."""

import os
import unittest
from unittest.mock import patch

import test_seat_account as seats
from agentkit import config, usage, watch

NAME = seats.NAME


class RemovedSubscription(unittest.TestCase):
    def setUp(self):
        self.seat = seat = seats.SeatAccount()
        self.addCleanup(seat.doCleanups)
        seat.setUp()
        seat.cfg["providers"]["anthropic"]["accounts"] = ["default"]
        config.save(seat.cfg)
        config.update_session(NAME, account="second", home_account="second")
        (seat.root / ".claude-second").mkdir()
        (seat.root / ".claude-second/projects").symlink_to(seat.root / ".claude/projects")
        seat.pane = seats.LIMIT

    def default_used(self, used):
        self.seat.meters(used, 20)
        self.seat.cached(lambda providers: providers["anthropic"]["accounts"].pop("second"))

    def stays_then_moves(self):
        seat = self.seat
        before, pane = config.session_record(NAME), seat.pane
        with patch.object(usage, "mark_exhausted") as park:
            seat.refusal_tick()
            watch.type_into.assert_not_called()
            self.assertEqual(seat.commands, [])
            self.assertEqual(seat.pane, pane)
            self.assertEqual(config.session_record(NAME), before)
            self.assertFalse(watch.seat_read(NAME).get("usage_wait"))
            park.assert_not_called()

        self.default_used(30)
        seat.auth.return_value = (True, "signed in")
        seat.pane = seats.LIMIT
        seat.tick()
        self.assertEqual(len(seat.commands), 1)
        cmd = seat.commands[0]
        self.assertEqual(cmd[cmd.index("--resume") + 1], seats.CONVERSATION)
        self.assertEqual(config.session_record(NAME)["account"], "default")
        # the refused turn goes on there, and that refusal, drawn again, is not charged to it
        self.assertIn(watch.ACCOUNT_LINE, cmd)
        seat.pane = seats.LIMIT
        seat.tick()
        self.assertFalse(usage.held(seat.cfg)["anthropic"]["accounts"]["default"]["exhausted"])
        self.assertEqual(len(seat.commands), 1)
        self.assertEqual(seat.typed, [])
        self.assertEqual({call.kwargs["account"] for call in seat.auth.call_args_list}, {"default"})

    def test_only_listed_login_cannot_sign_in(self):
        self.default_used(30)
        self.seat.auth.return_value = (False, "signed out")
        self.stays_then_moves()

    def test_only_listed_login_is_spent(self):
        self.default_used(100)
        self.stays_then_moves()

    def test_a_draft_holds_the_move_even_with_room(self):
        self.default_used(30)
        self.seat.pane = (seats.REPO / "tests/fixtures/claude-draft-pane.txt").read_text()
        self.stays_then_moves()

    def moves_silently_and_uncharged(self):
        seat = self.seat
        self.default_used(30)
        seat.tick()
        self.assertEqual(config.session_record(NAME)["account"], "default")
        self.assertNotIn(watch.ACCOUNT_LINE, seat.commands[0])
        config.plan_path(NAME).write_text("- [ ] Finish the endpoint\n")
        seat.pane = seats.LIMIT
        seat.tick()
        self.assertIsNone(watch.seat_read(NAME).get("usage_wait"))
        self.assertFalse(usage.held(seat.cfg)["anthropic"]["accounts"]["default"]["exhausted"])
        self.assertEqual((len(seat.commands), seat.typed), (1, []))

    def test_a_refusal_acted_on_before_is_not_charged_to_the_next_login(self):
        watch.seat_write(NAME, usage_refusal={
            "line": "Usage limit reached", "at": self.seat.now - 600, "handled": True})
        self.moves_silently_and_uncharged()

    def test_a_done_plan_s_refusal_is_not_charged_to_the_next_login(self):
        plan = config.plan_path(NAME)
        plan.write_text("- [x] Finish the endpoint\n")
        os.utime(plan, (self.seat.now - 120,) * 2)
        self.moves_silently_and_uncharged()

    def test_a_late_reading_brings_no_removed_login_back(self):
        self.default_used(30)
        cfg = self.seat.cfg
        listed = {**cfg, "providers": {**cfg["providers"], "anthropic": {
            **cfg["providers"]["anthropic"], "accounts": ["default", "second"]}}}
        usage.record_turn_meters(listed, "anthropic", [{
            "name": "weekly_all", "used": 77, "window_secs": 604800,
            "resets_at": self.seat.now + 3600}], account="second")
        read = usage.held(cfg)["anthropic"]
        self.assertEqual(([m["used"] for m in read["meters"]], list(read["accounts"])),
                         ([30], ["default"]))

    def test_listed_login_still_retries_an_ordinary_stall(self):
        config.update_session(NAME, account="default", home_account="default")
        self.default_used(30)
        self.seat.pane = "API Error: 500 server error"
        self.seat.refusal_tick()
        self.assertEqual((self.seat.typed, self.seat.commands), (["continue"], []))


if __name__ == "__main__":
    unittest.main()
