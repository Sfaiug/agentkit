"""Threads asking for the same process reading share one ps."""

from concurrent.futures import ThreadPoolExecutor
import subprocess
from threading import Event
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import orch


class ParallelReading(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(orch._PROCESSES, clear=True))
        self.clock = self.enterContext(patch.object(orch.time, "monotonic", return_value=1000))
        self.sample = subprocess.CompletedProcess(["ps"], 0, "7 1 claude\n")
        self.asking = []

        def ps(*_args, **_kw):
            self.wait_for_group()
            return self.sample

        self.run_ps = self.enterContext(patch.object(subprocess, "run", side_effect=ps))

    def wait_for_group(self):
        for started in self.asking:
            self.assertTrue(started.wait(5))

    def together(self, read):
        def ask(started):
            started.set()
            return read()

        self.asking = [Event() for _ in range(5)]
        with ThreadPoolExecutor(5) as pool:
            first, *others = pool.map(ask, self.asking)
        for table in others:
            self.assertIs(table, first)
        return first

    def test_one_reading_when_cold_and_one_at_expiry(self):
        first = self.together(orch.processes)
        self.assertIn(7, first)
        self.run_ps.assert_called_once()
        self.clock.return_value += orch.AGENT_LOOK_EVERY
        self.assertIsNot(self.together(orch.processes), first)
        self.assertEqual(self.run_ps.call_count, 2)

    def test_failure_is_shared_until_expiry(self):
        self.sample.returncode = 1
        self.assertIsNone(self.together(orch.processes))
        self.sample.returncode = 0
        self.assertIsNone(orch.processes())
        self.run_ps.assert_called_once()
        self.clock.return_value += orch.AGENT_LOOK_EVERY
        self.assertIn(7, orch.processes())

    def test_missing_pane_refreshes_the_held_table_once(self):
        def pids():
            # Pause after fetching the old table, before deciding to discard it.
            self.wait_for_group()
            yield 8

        with orch.one_reading():
            self.assertNotIn(8, orch.processes())
            self.sample.stdout += "8 1 codex\n"
            refreshed = self.together(lambda: orch.processes_of(pids()))
            self.assertIn(8, refreshed)
            self.assertIs(orch.processes(), refreshed)
            self.assertEqual(self.run_ps.call_count, 2)

    def test_reading_lasts_until_the_last_holder_leaves(self):
        joined, left = Event(), Event()

        def later():
            with orch.one_reading():
                first = orch.processes()
                joined.set()
                self.assertTrue(left.wait(5))
                self.assertIs(orch.processes(), first)
                return first

        with ThreadPoolExecutor(1) as pool:
            before = orch.processes()
            with orch.one_reading():
                held = orch.processes()
                self.assertIsNot(held, before)
                other = pool.submit(later)
                self.assertTrue(joined.wait(5))
            self.clock.return_value += orch.AGENT_LOOK_EVERY
            left.set()
            self.assertIs(other.result(), held)
        self.assertIsNot(orch.processes(), held)
        self.assertEqual(self.run_ps.call_count, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
