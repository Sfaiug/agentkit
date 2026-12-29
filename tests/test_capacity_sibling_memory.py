"""An idle suite turn can outlive the memory that admitted it."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import unittest
from unittest.mock import Mock, patch

import test_capacity_shared_reserve as reserve
from agentkit import gate, host, orch


class SiblingMemory(unittest.TestCase):
    setUp = reserve.SharedReserve.setUp
    sample = reserve.SharedReserve.sample
    request = reserve.SharedReserve.request

    @contextmanager
    def running(self):
        self.sample(free=3500, cpu_wanted=0)
        with self.request() as hold:
            self.assertEqual(len(hold.slots), 5)
            self.sample(free=0, cpu_wanted=0)
            with patch.object(host, "host_readings") as memory, patch.object(host, "cpu_room") as cpu:
                first = hold.take(lambda: False)
                self.assertIsNotNone(first)
                memory.assert_not_called()
                cpu.assert_not_called()
            reserve.age_turns(hold)    # granted long enough ago that each piece looks again
            yield hold, first
        self.assertEqual(gate._heavy_held(), [])

    def test_only_live_headroom_limits_an_already_reserved_piece(self):
        for limits, waits in (
                ({"free": 1499}, True), ({"free": 1500}, False),
                ({"slice_memory_pressure": 11}, True), ({"slice_memory_pressure": 10}, False),
                ({"slice_memory_used_mb": 1501, "slice_memory_high_mb": 2000}, True),
                ({"unit_limits": [[1501, 2000]]}, True),
                ({"unit_memory_max_headroom_mb": 499}, True),
                ({"memory_groups": [["own", 500, 500], ["parent", 499, 4000]]}, True),
                ({"memory_groups": [["own", 500, 500]]}, False),
                ({"free": None, "memory_groups": [["own", None, 2000]]}, False),
                ({"free": float("nan"), "unit_memory_max_headroom_mb": float("inf"),
                  "memory_groups": [["own", False, 2000]]}, False)):
            with self.subTest(limits=limits), self.running() as (hold, first):
                self.sample(cpu_wanted=0, **limits)
                claim = Mock(return_value=True)

                def recover(seconds):
                    self.assertEqual(seconds, gate.GATE_POLL)
                    self.assertEqual(wait.call_count, 1)
                    claim.assert_not_called()
                    self.assertFalse(hold.shown)
                    self.assertEqual(len(gate._heavy_held()), 5)
                    self.sample(free=1500, cpu_wanted=0)

                with patch.object(hold.lock, "wait", side_effect=recover) as wait, \
                        patch.object(host, "cpu_room", wraps=host.cpu_room) as cpu, \
                        patch.object(host, "host_readings", wraps=host.host_readings) as memory:
                    second = hold.take(lambda: False, claim=claim)
                self.assertEqual((wait.call_count, hold.uneven), (int(waits), waits))
                self.assertEqual((cpu.call_count, memory.call_count), (1 + waits, 1 + waits))
                claim.assert_called_once_with()
                self.assertEqual(set(hold.slots) - set(hold.idle), {first, second})

    def test_the_count_that_granted_a_measured_suite_its_turns_starts_all_their_pieces(self):
        for ago, mem_mb, start in ((gate.GATE_POLL - 5, 500, 4), (gate.GATE_POLL, 500, 0),
                                   (0, gate._Estimate(500), 0)):
            with self.subTest(ago=ago, mem_mb=mem_mb), self.running() as (hold, _):
                reserve.age_turns(hold, ago)
                hold.cost = (1, mem_mb)
                with patch.object(hold.lock, "wait") as wait:
                    pieces = [hold.take(lambda: wait.called) for _ in range(4)]
                self.assertEqual((4 - pieces.count(None), hold.uneven), (start, not start))

    def test_a_grant_answers_for_one_piece_at_its_own_price(self):
        for name, spend in (("a short piece ended", lambda hold: hold.give(hold.take(lambda: False))),
                            ("a new price", lambda hold: hold.suite((1, 600)))):
            with self.subTest(name), self.running() as (hold, _):
                reserve.age_turns(hold, 0)
                spend(hold)
                with patch.object(hold.lock, "wait") as wait:
                    self.assertIsNone(hold.take(lambda: wait.called))

    def test_recheck_without_waiting_when_one_of_two_siblings_finishes(self):
        with self.running() as (hold, first):
            self.sample(free=3500, cpu_wanted=0)
            self.assertIsNotNone(hold.take(lambda: False))
            self.sample(free=1000, cpu_wanted=0)
            read = host.host_readings

            def look(**kw):
                readings = read(**kw)
                if readings["free_mb"] == 1000:
                    self.sample(free=3500, cpu_wanted=0)
                    hold.give(first)
                return readings

            with patch.object(host, "host_readings", side_effect=look) as memory, \
                    patch.object(hold.lock, "wait") as wait:
                self.assertIsNotNone(hold.take(lambda: False))
            wait.assert_not_called()
            self.assertEqual(memory.call_count, 2)
            self.assertTrue(hold.uneven)

    def test_last_finish_or_stop_during_the_look_or_wait(self):
        for during in ("look", "wait"):
            for stop in (False, True):
                with self.subTest(during=during, stop=stop), self.running() as (hold, first), \
                        ThreadPoolExecutor(1) as pool:
                    claim = Mock(return_value=True)
                    stopped = False
                    read, wait = host.host_readings, hold.lock.wait

                    def finish():
                        nonlocal stopped
                        stopped = stop
                        hold.give(first)

                    def look(**kw):
                        if during == "look":
                            pool.submit(finish).result(timeout=10)
                        return read(**kw)

                    def waiting(seconds):
                        self.assertEqual(during, "wait")
                        self.assertEqual(seconds, gate.GATE_POLL)
                        pool.submit(finish)
                        self.assertTrue(wait(seconds))

                    with patch.object(hold, "more", side_effect=AssertionError("admission")), \
                            patch.object(host, "host_readings", look), \
                            patch.object(hold.lock, "wait", waiting):
                        taken = hold.take(lambda: stopped, claim=claim)
                    self.assertEqual(hold.waiting, 0)
                    self.assertFalse(hold.taking.locked())
                    if stop:
                        claim.assert_not_called()
                        self.assertIsNone(taken)
                        self.assertEqual(hold.idle, hold.slots)
                        self.assertEqual(len(gate._heavy_held()), 1)
                    else:
                        claim.assert_called_once_with()
                        self.assertIs(taken, first)

    def test_live_group_after_the_cpu_look_without_a_second_sample_window(self):
        with self.running() as (hold, first):
            del os.environ["AK_HOST_READINGS"]
            group = self.root / "own"
            group.mkdir()
            os.environ["AK_CGROUP_ROOT"] = str(self.root)
            (self.root / "membership").write_text("0::/own\n")
            os.environ["AK_CGROUP_FILE"] = str(self.root / "membership")
            (group / "memory.max").write_text(str(2000 << 20))
            used = group / "memory.current"
            used.write_text("0")

            def look():
                used.write_text(str(1501 << 20))
                return 8

            with patch.object(host, "PROC", self.root), patch.object(host, "cpu_room", look), \
                    patch.object(orch, "slice_cgroup", return_value=group), \
                    patch.object(host, "_cpu_rates") as rates, patch.object(hold.lock, "wait") as wait:
                claim = Mock(return_value=True)
                self.assertIsNone(hold.take(lambda: wait.called, claim=claim))
                claim.assert_not_called()
                self.assertEqual((hold.slots, hold.idle), ([first], []))
                wait.assert_called_once_with(gate.GATE_POLL)
                rates.assert_not_called()


if __name__ == "__main__":
    unittest.main()
