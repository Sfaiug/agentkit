"""On a seat's `c`, Switch asks before a move inside its conversation."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.seats import PANE, SEAT, Seats
from agentkit import config, harness, menu, watch


class SwitchInsideConversationAsksFirst(Seats):
    def setUp(self):
        super().setUp()
        self.dead = False
        self.selected = config.load_session(self.cfg, SEAT)
        self.asked = []
        self.enterContext(patch.object(config, "harness_present", return_value=True))
        self.enterContext(patch.object(harness.Harness, "seat_auth", return_value=(True, "")))
        self.enterContext(patch.object(watch, "announce_state"))
        self.enterContext(patch.object(watch, "move_behind",
                                       lambda seat: watch.tell_owed(seat, lambda _: None, self.cfg)))

    def tmux(self, *args, **kw):
        if args[0] == "show-options":
            return 0, PANE
        if args[-1] == "#{session_name}":
            return 0, self.seat["name"]
        if args[-1] == "#{pane_dead}":
            return 0, "1" if self.dead else "0"
        return super().tmux(*args, **kw)

    def decline(self, question, meaning, answer):
        self.asked.append(answer)
        return False

    def mark(self, ask):
        self.assertEqual(menu.session_mark(self.cfg, SEAT, self.selected, "fable", 0, {}, ask), "")

    def test_declining_after_a_rename_leaves_the_record_and_pane_alone(self):
        renamed = self.seat["name"] = "acme-guides"
        config.rename_session(SEAT, renamed)
        before = config.session_path(renamed).read_bytes()
        self.mark(self.decline)
        self.assertEqual(self.asked, ["Switch"])
        self.assertEqual(config.session_path(renamed).read_bytes(), before)
        self.assertEqual((self.selected["orchestrator"], self.typed), ("opus", []))
        self.assertFalse(watch.seat_read(renamed).get("owed_lines"))

    def test_switch_moves_inside_the_conversation(self):
        switch = Mock(return_value=True)
        self.mark(switch)
        switch.assert_called_once_with(f"Move {SEAT} to Fable 5.1?",
                                       "Its conversation goes on.", "Switch")
        self.assertEqual(config.load_session(self.cfg, SEAT)["orchestrator"], "fable")
        self.assertEqual(self.typed, ["/model claude-fable-5-1", "/effort xhigh"])

    def test_a_dead_pane_asks_restart_alone(self):
        self.dead = True
        self.mark(self.decline)
        self.assertEqual(self.asked, ["Restart"])

    def test_a_pane_that_ends_during_switch_still_asks_before_restarting(self):
        def ask(question, meaning, answer):
            self.asked.append(answer)
            self.dead = True
            return answer == "Switch"

        self.mark(ask)
        self.assertEqual(self.asked, ["Switch", "Restart"])

    def test_an_effort_step_asks_nothing(self):
        self.assertEqual(menu.seat_effort(self.cfg, SEAT, self.selected, "opus", "max",
                                          self.decline, providers={}), "")
        self.assertEqual((self.asked, self.typed), ([], ["/effort max"]))


if __name__ == "__main__":
    unittest.main()
