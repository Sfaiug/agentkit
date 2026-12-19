"""A damaged time on one run waiting for or holding a slot stops no admission and ranks as none.

Offline: temporary state, invented seats, fake processes and healthy host readings.
"""

import shutil
import unittest

from test_admission_seats_in_turn import AdmissionFixture
from agentkit import config, gate

DAMAGED = ("2026-12-19T10:00:00", "150", "", [150], {}, True, False, 0, -1, -0.5,
           float("nan"), float("inf"), float("-inf"), 10 ** 400, -10 ** 400)
SEATS = (("acme", "acme", "acme"), ("acme", "fix-api", "docs"))


class QueueDates(AdmissionFixture, unittest.TestCase):
    def assert_line(self, expected, **times):
        """Both readers put runs of those (queued_at, started_at) in that order, on one seat and
        on three, and leave every record as it was."""
        for seats in SEATS:
            with self.subTest(seats=seats, times=times):
                for (name, (queued_at, started_at)), seat in zip(times.items(), seats):
                    self.queued(name, queued_at, seat, started_at=started_at)
                saved = {name: (config.RUNS / name / "run.json").read_bytes() for name in times}
                self.assert_order(list(expected))
                seat_of = dict(zip(times, seats))
                for seat in seats:
                    first = next(name for name in expected if seat_of[name] == seat)
                    self.assertIn(f"`ak wait {first}`", gate.seat_full(seat, 1))
                for name, record in saved.items():
                    self.assertEqual((config.RUNS / name / "run.json").read_bytes(), record)
            shutil.rmtree(config.RUNS)
            config.RUNS.mkdir()

    def test_a_damaged_queue_time_falls_back_to_the_start(self):
        for damaged in (None, *DAMAGED):    # None: a record older than `queued_at`
            for started_at, expected in ((50, "bac"), (100, "abc"), (150.5, "abc"),
                                         (200, "abc"), (300, "acb")):
                self.assert_line(expected, a=(100, 900), b=(damaged, started_at), c=(200, 1))

    def test_a_run_with_no_usable_time_has_no_recorded_arrival(self):
        for damaged in (None, *DAMAGED):
            for queued_at, started_at in ((damaged, damaged), (damaged, None), (None, damaged)):
                self.assert_line("bac", a=(100, 100), b=(queued_at, started_at), c=(200, 200))
        self.assert_line("abc", a=("", "never"), b=(None, None), c=(True, -1))

    def test_a_usable_queue_time_stands_whatever_the_start_says(self):
        for started_at in (None, 50, *DAMAGED):
            self.assert_line("abc", a=(100, 100), b=(150, started_at), c=(200, 200))

    def test_a_holder_with_no_usable_slot_start_is_the_one_to_wait_for(self):
        for started_at, first in ((150, "a"), (50, "b"), *((damaged, "b") for damaged in DAMAGED)):
            with self.subTest(started_at=started_at):
                for name, at in (("a", 100), ("b", started_at)):
                    self.queued(name, 1, "acme", state="running", slot_waiting=False, pid=1,
                                slot_started_at=at)
                self.queued("c", 300, "acme")
                reason = gate.seat_full("acme", 2)
                self.assertIn("has 1 waiting and 2 holding", reason)
                self.assertIn(f"`ak wait {first}`", reason)
            shutil.rmtree(config.RUNS)
            config.RUNS.mkdir()

    def test_future_times_and_whole_numbers_rank_exactly(self):
        ahead = 2 ** 60     # past a float's whole numbers: rounded, these two would tie
        self.assert_line("cba", a=(ahead + 1, 1), b=(ahead, 1), c=(200, 200))
        self.assert_line("cba", a=("damaged", ahead + 1), b=(True, ahead), c=(200, 200))


if __name__ == "__main__":
    unittest.main()
