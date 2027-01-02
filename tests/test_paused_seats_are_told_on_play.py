"""ak types no line of its own but a move's into a paused seat, and defers it (`watch._send_line`)."""

import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, handback, notify, orch, watch


class PausedSeatsAreToldOnPlay(Sandbox):
    def test_a_line_of_aks_waits_for_play_and_pages_nobody(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.set_seat_paused("acme", True)
        seat, log = {"name": "acme"}, []
        with patch.object(watch, "pane_unread", return_value=False), \
                patch.object(watch, "off_composer", return_value=False), \
                patch.object(orch, "tmux_out", return_value=(0, "")) as keys, \
                patch.object(notify, "shaped") as card:
            self.assertIsNone(watch._send_line(seat, "run parser PASS", log.append))
            self.assertEqual(watch.untyped(seat), ("the owner paused it", False))
            self.assertFalse(watch.tell_parked("parser", "round 1", "acme", log.append, {}))
            self.assertEqual((keys.call_count, card.call_count, log), (0, 0, []))
            self.assertTrue(watch._send_line(seat, "yes", log.append, source="owner"))
            config.set_seat_paused("acme", False)
            self.assertTrue(watch._send_line(seat, "run parser PASS", log.append))

    def test_a_seat_paused_during_parked_lookup_pages_nobody(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])

        def pause_during_lookup(name):
            config.set_seat_paused(name, True)
            return True

        with patch.object(handback, "launcher_watched", side_effect=pause_during_lookup), \
                patch.object(orch, "find", return_value={"name": "acme"}), \
                patch.object(watch, "type_into", return_value=None), \
                patch.object(notify, "shaped", return_value=0) as card:
            self.assertFalse(watch.tell_parked("parser", "round 1", "acme", lambda _: None, {}))
        self.assertEqual(card.call_count, 0)


if __name__ == "__main__":
    unittest.main()
