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
        (self.proc / "stat").write_text("procs_running 4\n")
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
            self._advance(delay)
            if len(pauses) == 2:
                during()

        def poll(seconds):
            self.assertEqual((seconds, wait.call_count), (gate.GATE_POLL, 1))
            claim.assert_not_called()
            if recover:
                recover()

        with patch.object(host.time, "sleep", advance), \
                patch.object(host, "_procs_running", wraps=host._procs_running) as counts, \
                patch.object(held.lock, "wait", side_effect=poll) as wait:
            taken = held.take(lambda: wait.called and not recover, claim=claim)
        looks = 1 + bool(recover)
        self.assertEqual(pauses, [0.25] * (4 * looks))
        self.assertEqual(counts.call_count, 5 * looks)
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

    def test_no_free_core_holds_a_suite_for_half_a_minute_once_and_no_memory_as_long_as_it_lasts(self):
        meminfo = self.proc / "meminfo"
        # A sibling's end brings a look forward, which can fall just short of the half minute.
        for held_by, wake in ((None, None), (None, 29.9), ("memory", None), ("share", None), ("estimate", None)):
            with self.subTest(held_by=held_by, wake=wake), self.running() as (held, first):
                self.assertIsNotNone(held.take(lambda: False))
                (self.proc / "stat").write_text("procs_running 60\n")      # others' tests all night
                room = meminfo.read_text()
                if held_by == "share":
                    self.write_waiter(queued_at=500)
                    self.set_rates(check=4, run=10, wait=5)
                else:
                    (config.RUNS / ".slots.queue").unlink()
                if held_by == "memory":
                    meminfo.write_text("MemTotal: 67108864 kB\nMemAvailable: 1024 kB\n")

                def waited():
                    return (self.clock - begun) / 1e9

                def poll(seconds):
                    if wake and waited() < wake <= waited() + seconds:
                        self._advance(wake - waited())
                        held.give(first)
                    else:
                        self._advance(seconds)

                start, pauses = self.clock, []
                held.asked = None    # the look above went by another clock than the one below
                if held_by == "estimate":
                    held.cost = held.cost[0], gate._Estimate(held.cost[1])

                def sleep(seconds):
                    pauses.append(seconds)
                    self._advance(seconds)

                try:
                    with patch.object(gate.time, "monotonic", lambda: (self.clock - start) / 1e9), \
                            patch.object(host, "cpu_room", wraps=host.cpu_room) as cpu, \
                            patch.object(host.time, "sleep", side_effect=sleep), \
                            patch.object(held.lock, "wait", side_effect=poll):
                        # The next piece waits out the half minute, and the one after it none,
                        # or its own where nobody measured what a piece takes.
                        starts = held_by in (None, "estimate")
                        for looks, soonest, latest in (
                                ((2, 30, 47),) * 2 if held_by == "estimate" else
                                ((3 if wake else 2, 30, 47), (0, 0, 1)) if starts else ((2, 600, 620),)):
                            cpu.reset_mock()
                            pauses.clear()
                            begun = self.clock
                            taken = held.take(lambda: waited() > 600)
                            self.assertEqual(taken is not None, starts)
                            self.assertEqual(cpu.call_count, looks)
                            after = pauses[4 * looks:]
                            self.assertTrue(after and all(0.5 <= s <= 1.0 for s in after), after)
                            self.assertTrue(soonest <= waited() <= latest, waited())
                finally:
                    meminfo.write_text(room)

    def test_missing_counters_leave_the_runnable_check_intact(self):
        for running in (19, 20):
            with self.subTest(running=running), self.running() as (held, _):
                (self.proc / "stat").write_text(f"procs_running {running}\n")
                for path in self.rates:
                    (path if path.name == "cpu.pressure" else path / "cpu.stat").unlink()
                self.rates.clear()
                self.take(held, running == 20)


if __name__ == "__main__":
    unittest.main()
