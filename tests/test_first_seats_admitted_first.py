"""A first seat takes the next free slot, under the same host limits."""

import os
import unittest
from unittest.mock import patch

from test_admission_seats_in_turn import AdmissionFixture, READINGS
from agentkit import config, gate, host, look, record


class FirstSeats(AdmissionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        cfg = config.load()
        for name in ("acme", "fix-api"):
            config.save_session(cfg, name, "opus", ["opus"])
        config.set_seat_first("acme", True)

    def pair(self):
        self.queued("earlier", 1, "fix-api")
        self.queued("later", 2, "acme")

    def test_the_earlier_run_polls_first_but_the_later_one_takes_the_slot(self):
        self.pair()
        self.assertFalse(self.claim("earlier"))
        self.assertEqual(gate.slot_queue()[2], ["later", "earlier"])
        self.assertTrue(self.claim("later"))

    def test_the_slot_must_be_free(self):
        self.queued("holder", 1, "fix-api")
        self.assertTrue(self.claim("holder"))
        self.queued("later", 2, "acme")
        self.assertFalse(self.claim("later"))
        self.assertEqual(self.state("later")["slot_wait_kind"], "count")
        self.assertEqual(self.state("holder")["state"], "running")

    def test_memory_and_pinned_load_still_hold_the_first_seat(self):
        self.pair()
        for kind, readings in (("memory", {"free_mb": 0}), ("load", {"load": 9})):
            with patch.dict(os.environ, {"AK_MAX_LOAD": "8"}), \
                    patch.object(host, "host_readings", return_value={**READINGS, **readings}):
                self.assertFalse(self.claim("later"))
                self.assertEqual(self.state("later")["slot_wait_kind"], kind)

    def test_runs_standing_still_for_the_cpu_hold_the_others_alone(self):
        starved = {**READINGS, "building_cpu_used": 5, "building_cpu_waited": 20}
        with patch.object(host, "host_readings", return_value=starved):
            self.queued("earlier", 1, "fix-api")
            self.assertFalse(self.claim("earlier"))
            self.assertEqual(self.state("earlier")["slot_wait_kind"], "cpu")
            self.queued("later", 2, "acme")
            self.assertTrue(self.claim("later"))

    def test_clearing_reorders_already_waiting_runs(self):
        self.pair()
        self.assertFalse(self.claim("earlier"))
        config.set_seat_first("acme", False)
        self.assert_order(["earlier", "later"])
        self.assertTrue(self.claim("earlier"))

    def test_a_screen_can_change_the_mark_through_the_old_name(self):
        self.pair()
        with look.one_look():
            self.assertEqual(config.resolve_session("acme"), "acme")
            with look.aside():
                config.rename_session("acme", "docs")
            config.set_seat_first("acme", False)
            self.assert_order(["earlier", "later"])
            config.set_seat_first("acme", True)
            self.assertTrue(self.claim("later"))

    def test_old_and_new_launch_names_share_one_mark_and_one_turn(self):
        self.pair()
        config.rename_session("acme", "build")
        self.queued("new", 3, "build")
        self.assert_order(["later", "new", "earlier"])
        with patch.object(config, "seat_first", wraps=config.seat_first) as read:
            self.assertTrue(self.claim("later"))
            self.assertEqual(read.call_count, 2)

    def test_seatless_runs_keep_their_own_turns_in_the_other_class(self):
        self.queued("acme", 1)
        self.queued("solo", 2)
        self.queued("other", 3, "fix-api")
        self.queued("last", 4, "acme")
        self.assert_order(["last", "acme", "solo", "other"])

    def test_even_green_deliveries_only_pass_waiters_in_their_class(self):
        self.queued("green", 1, "fix-api", waiting_on={"land": "tree"})
        self.queued("urgent", 2, first=True)
        self.queued("fresh", 3, "acme")
        self.assert_order(["fresh", "green", "urgent"])
        self.assertFalse(self.claim("green"))
        self.assertFalse(self.claim("urgent"))
        self.assertTrue(self.claim("fresh"))
        self.assertTrue(self.claim("green"))

    def test_first_seats_share_turns_within_each_run_priority(self):
        config.set_seat_first("fix-api", True)
        self.queued("one", 1, "acme")
        self.queued("two", 2, "acme")
        self.queued("peer", 3, "fix-api")
        self.queued("round", 4, "acme", round_summaries=[{}])
        self.queued("urgent", 5, "fix-api", first=True)
        self.assert_order(["urgent", "round", "one", "peer", "two"])

    def test_a_new_batch_joins_the_same_round_even_across_classes(self):
        self.queued("early", 1, "docs")
        self.queued("second", 2, "docs")
        self.queued("one", 3, "acme")
        self.queued("two", 4, "acme")
        self.assertTrue(self.claim("one"))
        self.queued("new", 5, "fix-api")
        self.assertFalse(self.claim("new"))
        with record.record(config.RUNS / "one") as state:
            state["state"] = "pass"
        self.assert_order(["two", "early", "second", "new"])
        config.set_seat_first("acme", False)
        self.assert_order(["early", "second", "two", "new"])
        config.set_seat_first("acme", True)
        config.set_seat_first("fix-api", True)
        self.assertFalse(self.claim("new"))
        self.assertTrue(self.claim("two"))


if __name__ == "__main__":
    unittest.main()
