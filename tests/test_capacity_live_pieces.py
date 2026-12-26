"""A reserved turn beside a running piece still has to fit the landing line's live CPU share."""

from contextlib import contextmanager
import unittest
from unittest.mock import Mock, patch

from test_capacity_shared_demand import SharedDemandFixture
from agentkit import config, gate, host


class LivePieces(SharedDemandFixture, unittest.TestCase):
    @contextmanager
    def running(self):
        self.write_waiter(queued_at=995)
        self.set_rates(run=10, wait=5)
        with self.hold() as held:
            self.assertEqual(len(held.slots), 14)
            with patch.object(host, "cpu_room", side_effect=AssertionError("first piece")):
                first = held.take(lambda: False)
            self.assertIsNotNone(first)
            yield held, first

    def take(self, held, waits, during=lambda: None, recover=None):
        claim = Mock(return_value=True)
        pauses = []

        def advance(delay):
            self.assertFalse(held.lock._is_owned())
            pauses.append(delay)
            self._advance(delay / 2)
            during()
            self._advance(delay / 2)

        def poll(seconds):
            self.assertEqual((seconds, wait.call_count), (gate.GATE_POLL, 1))
            claim.assert_not_called()
            if recover:
                recover()

        with patch.object(host.time, "sleep", advance), \
                patch.object(held.lock, "wait", side_effect=poll) as wait:
            taken = held.take(lambda: wait.called and not recover, claim=claim)
        self.assertEqual(pauses, [1] * (1 + bool(recover)))
        self.assertEqual(wait.call_count, int(waits))
        self.assertEqual(taken is None, waits and recover is None)
        self.assertEqual(claim.call_count, int(taken is not None))
        return taken

    def test_older_run_leaves_four_busy_cores_no_room_until_use_falls(self):
        with self.running() as (held, first):
            self.write_waiter(queued_at=500)
            self.set_rates(check=4, run=10, wait=5)
            second = self.take(held, True, recover=lambda: self.set_rates(check=3, run=10, wait=5))
            self.assertEqual(set(held.slots) - set(held.idle), {first, second})

    def test_a_burst_counts_only_for_its_part_of_the_window(self):
        for start, waits in ((0, False), (2, True)):
            with self.subTest(start=start), self.running() as (held, _):
                self.write_waiter(queued_at=500)
                self.set_rates(check=start, run=10, wait=5)

                def burst():
                    # Six busy cores in the second half give a mean of three or four.
                    for group in (self.cgroups, self.slice_dir, self.runs_dir, self.worker_dir):
                        self.rates[group] += 6 - start

                self.take(held, waits, burst)

    def test_queue_arrives_or_clears_during_the_look(self):
        queue = config.RUNS / ".slots.queue"

        def arrive():
            self.write_waiter(queued_at=500)

        for arrives in (True, False):
            with self.subTest(arrives=arrives), self.running() as (held, _):
                self.set_rates(check=4, run=10, wait=5)
                if arrives:
                    queue.unlink()
                else:
                    arrive()
                self.take(held, arrives, arrive if arrives else queue.unlink)

    def test_latest_cpu_ceiling_and_unused_share(self):
        quota = self.runs_dir / "cpu.max"
        for run, waits in ((5, True), (2, False)):
            with self.subTest(run=run):
                quota.unlink(missing_ok=True)
                with self.running() as (held, _):
                    self.write_waiter(queued_at=500)
                    self.set_rates(check=2, run=run, wait=2)
                    self.take(held, waits, lambda: quota.write_text("1000000 100000\n"))

    def test_without_a_queue_only_sustained_contention_holds_a_piece(self):
        for wait, waits in ((3, False), (4, True)):
            with self.subTest(wait=wait), self.running() as (held, _):
                (config.RUNS / ".slots.queue").unlink()
                self.set_rates(check=14, run=3, wait=wait)
                self.take(held, waits)

    def test_missing_counters_leave_the_check_s_own_wait_intact(self):
        for waits in (0.4, 0.6):
            with self.subTest(waits=waits), self.running() as (held, _):
                for path in self.rates:
                    (path if path.name == "cpu.pressure" else path / "cpu.stat").unlink()
                self.rates = {self.worker_dir / "cpu.pressure": waits}
                self._advance()
                self.take(held, waits > 0.5)


if __name__ == "__main__":
    unittest.main()
