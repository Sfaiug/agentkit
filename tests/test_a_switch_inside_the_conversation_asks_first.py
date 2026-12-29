"""On a seat's `c`, Switch asks before a move inside its conversation."""

from pathlib import Path
import signal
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
        hung_up = Mock()
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, hung_up))

        class Disconnect(menu.Fetch):
            def start(self):
                super().start()
                signal.raise_signal(signal.SIGHUP)    # the worker can already be saving the move

        with patch.object(menu, "Fetch", Disconnect):
            self.mark(switch)
        hung_up.assert_not_called()
        switch.assert_called_once_with(f"Move {SEAT} to Fable 5.1?",
                                       "Its conversation goes on.", "Switch")
        self.assertEqual(config.load_session(self.cfg, SEAT)["orchestrator"], "fable")
        self.assertEqual(self.typed, ["/model claude-fable-5-1", "/effort xhigh"])

    def test_a_dead_pane_asks_restart_alone(self):
        self.dead = True
        self.mark(self.decline)
        self.assertEqual(self.asked, ["Restart"])

    def test_no_process_slot_refuses_the_pane_check_and_the_move(self):
        before = config.session_path(SEAT).read_bytes()
        with patch("subprocess.Popen", side_effect=BlockingIOError("no process slot")):
            for ask in (self.decline, None):
                note = menu.session_mark(self.cfg, SEAT, self.selected, "fable", 0, {}, ask)
                self.assertIn("no process slot", note)
        self.assertEqual((self.asked, self.typed), ([], []))
        self.assertEqual(config.session_path(SEAT).read_bytes(), before)

    def test_switch_checks_the_release_again_when_confirmed(self):
        path = config.session_path(SEAT)
        before = path.read_bytes()
        listing = config._kept("claude") / f"{config.DEFAULT_ACCOUNT}.json"
        listing.parent.mkdir(parents=True)

        def confirm(question, meaning, action):
            self.assertEqual(action, "Switch")
            listing.write_text('{"models": [{"id": "claude-fable-5-2"}]}')
            if retarget:
                self.assertIn("Fable 5.2", question)
                latest = config.load()
                latest["models"]["fable"]["model"] = "claude-fable-5-1"
                config.save(latest)
            return True

        for retarget in (False, True):
            if retarget:
                self.cfg["models"]["fable"]["model"] = "claude-fable-5-2"
                config.save(self.cfg)
            held = self.cfg, menu.config_mark()
            with self.subTest(retarget=retarget), patch.object(menu, "_held", held):
                note = menu.flip_mark(self.cfg, SEAT, self.selected, {}, "fable", 0, {}, confirm)
                self.assertEqual(note, menu.CHANGED if retarget else "Fable 5.2 is out: no new mark here")
                self.assertEqual((path.read_bytes(), self.typed), (before, []))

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
