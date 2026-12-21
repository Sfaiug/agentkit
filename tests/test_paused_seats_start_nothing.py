"""A paused seat's run yet to hold its first slot queues on play; a started one goes on."""

import os
import unittest
from unittest.mock import patch

from test_admission_seats_in_turn import AdmissionFixture
from agentkit import config, gate, history


class PausedSeatsStartNothing(AdmissionFixture, unittest.TestCase):
    def test_a_fresh_run_queues_on_play(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        self.queued("fresh", 1, "acme", pid=os.getpid())
        config.set_seat_paused("acme", True)
        with patch.object(gate, "_sleep_poll", side_effect=[None, RuntimeError]), \
                patch.object(history, "add_wait") as waited, self.assertRaises(RuntimeError):
            gate.wait_for_slot(config.RUNS / "fresh")
        self.assertFalse(waited.called)
        self.queued("started", 2, "acme", slot_started_at=1)
        self.queued("other", 3, "fix-api")
        self.assertEqual(gate.slot_note(self.state("fresh")), "waiting · its session is paused")
        self.assert_order(["started", "other"])
        config.set_seat_paused("acme", False)
        self.assert_order(["started", "other", "fresh"])


if __name__ == "__main__":
    unittest.main()
