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

    def test_playing_a_paused_seat_counts_no_slot_wait_for_the_hold(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        self.queued("fresh", 1, "acme", pid=os.getpid())
        (config.RUNS / "fresh" / "log.txt").write_text("launch\n")
        config.set_seat_paused("acme", True)
        with patch.object(gate, "_sleep_poll",
                          side_effect=lambda *_a: config.set_seat_paused("acme", False) and None), \
                patch.object(history, "add_wait") as waited:
            state = gate.wait_for_slot(config.RUNS / "fresh")
        self.assertEqual(state["state"], "running")
        self.assertFalse(waited.called)
        self.assertEqual((config.RUNS / "fresh" / "log.txt").read_text(), "launch\n")

    def test_renames_exceptions_and_missing_or_unreadable_records(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.rename_session("acme", "build")
        config.set_seat_paused("build", True)
        self.queued("renamed", 1, "acme")
        self.assertFalse(self.claim("renamed"))
        self.assertIsNotNone(gate.seat_full("build", 1))
        self.queued("first", 2, "acme", first=True)
        self.queued("land", 3, "acme", waiting_on={"land": "tree"})
        self.queued("fix", 4, "acme", waiting_on={"fix": {}})
        self.queued("seatless", 5)
        self.queued("missing", 6, "no-such-seat")
        self.assert_order(["land", "first", "fix", "seatless", "missing"])
        self.assertTrue(gate.claim_slot({"run_id": "nested", "run_depth": 1, "launched_session": "acme"}))
        with patch.dict(os.environ, {"AK_MAX_RUNS": "0"}):
            self.assertTrue(gate.claim_slot({"run_id": "ungated", "run_depth": 0, "launched_session": "acme"}))
        config.session_path("build").write_text("{")
        self.assertEqual(gate.slot_note(self.state("renamed")), gate.slot_line(None))
        self.assert_order(["land", "first", "fix", "seatless", "missing", "renamed"])

    def test_a_paused_waiter_leaving_the_saved_queue_still_says_why(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        self.queued("earlier", 1)
        self.queued("change", 2, "acme")
        self.assertFalse(self.claim("change"))
        state = self.state("change")
        self.assertEqual(gate.slot_note(state), gate.slot_line(1))
        config.set_seat_paused("acme", True)
        self.assertEqual(gate.slot_note(state), gate.slot_line(None))
        self.assertTrue(self.claim("earlier"))
        self.assertEqual(gate.slot_queue()[2], [])
        self.assertEqual(gate.slot_note(state), gate.slot_line(None))
        with patch.object(gate.machine_setup, "pending", return_value=True), gate.slot_lock():
            held = dict(state, repo=str(config.HOME / "acme"))
            self.assertFalse(gate.claim_slot(held))
            self.assertEqual(gate.slot_note(held), "waiting for acme's setup on this machine")

    def test_resumed_run_moving_to_first_drops_the_pause_note(self):
        config.save_session(config.load(), "acme", "opus", ["opus"])
        config.set_seat_paused("acme", True)
        self.queued("fix-ui", 1)
        self.queued("fix-db", 2)
        self.queued("fix-api", 2, "acme")
        self.assertFalse(self.claim("fix-api"))
        state = self.state("fix-api")
        self.assertEqual(gate.slot_note(state), gate.slot_line(None))
        config.set_seat_paused("acme", False)
        self.assertEqual(gate.slot_note(state), gate.slot_line(2))
        self.assertTrue(self.claim("fix-ui"))
        self.assertEqual(gate.slot_note(state), gate.slot_line(1))
        self.assertTrue(self.claim("fix-db"))
        self.assertFalse(config.paused("acme"))
        self.assertEqual(gate.slot_queue()[2], ["fix-api"])
        self.assertEqual(gate.slot_counts(state)[1], 0)
        self.assertEqual(gate.slot_note(state), gate.slot_line(0))
        # Pausing again before the next poll keeps the run paused despite the saved queue.
        config.set_seat_paused("acme", True)
        self.assertEqual(gate.slot_counts(state)[1], None)
        self.assertEqual(gate.slot_note(state), gate.slot_line(None))
        # A resumed run that already held a slot or bypasses pause keeps its queue place.
        self.assertEqual(gate.slot_note({**state, "slot_started_at": 1}), gate.slot_line(0))
        self.assertEqual(gate.slot_note({**state, "first": True}), gate.slot_line(0))


if __name__ == "__main__":
    unittest.main()
