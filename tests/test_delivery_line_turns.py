"""A landing line ranks its next suite turn by the live waits' files, listing no run.

A run's record ranks behind every line's check and cuts only waits of its own rank, so neither a
line's check nor a waiter a file already ranks ahead of reads the run archive; every other waiter
still does, as a lander on code from before the files shows its wait only on its record.  The
fixture is tests/test_gate_landers.py's: real wait files and records of this process.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_gate_landers as landers
from agentkit import config, gate
from agentkit import record as run_record

ACME = landers.ACME


class LineTurns(unittest.TestCase):
    setUp = landers.GateLanders.setUp
    record, waiter = landers.GateLanders.record, landers.GateLanders.waiter

    def before(self, *args, listed):
        """`_gate_waiter_before` for `args`, having listed the runs or not as `listed` says."""
        with patch.object(run_record, "run_paths", wraps=run_record.run_paths) as runs:
            answer = gate._gate_waiter_before(None, *args)
        self.assertEqual(runs.called, listed, args)
        return answer

    def legacy(self):
        """Records older than every wait below: a round check's, a fork's with its file, and a
        lander's on code from before the files, whose wait only its record shows."""
        self.waiter("round", ACME, 100)
        self.waiter("fork", ACME, 200, landing=True)
        self.waiter("older-code", ACME, 300, landing=True, own_file=False)

    def test_a_line_ranks_against_other_lines_without_listing_a_run(self):
        self.legacy()
        none, some, unsaid = ("none", 2000, False), ("some", 1000, True), ("unsaid", 1500, None)
        wait = lambda name, since, holds: gate.landing_wait(True, since, name, True, holds)
        ask = lambda name, since, holds: self.before(name, since, True, True, holds, listed=False)
        self.stack.enter_context(wait(*none))
        self.assertFalse(ask(*none))
        # a fresh older line holding some goes after one holding none
        self.stack.enter_context(wait(*some))
        self.assertEqual([ask(*none), ask(*some)], [False, True])
        # a line on older code between them cuts the rank: the older one goes first
        with wait(*unsaid):
            self.assertEqual([ask(*none), ask(*some), ask(*unsaid)], [True, False, True])
        self.assertEqual([ask(*none), ask(*some)], [False, True])
        # a dead line's file on older code holds nobody back
        (config.RUNS / ".landing-wait-gone").write_text(
            '{"since": 1, "run_id": "gone", "line": true}')
        self.assertFalse(ask(*none))

    def test_a_round_or_fork_check_behind_a_line_lists_no_run(self):
        self.legacy()
        self.stack.enter_context(gate.landing_wait(True, 9000, "line", True, False))
        self.assertTrue(self.before("round-check", 50, listed=False))
        self.assertTrue(self.before("fork-check", 50, True, listed=False))

    def test_an_older_record_still_holds_a_fork_or_round_back(self):
        fork = ("fork-check", 2000, True, False, False)
        with gate.landing_wait(True, 500, "fork", False, True):
            # a fork's file of its rank holding some goes after it, holding none
            self.assertFalse(self.before(*fork, listed=True))
            # but not after a lander on older code, whose wait only its record shows
            self.waiter("older-code", ACME, 1000, landing=True, own_file=False)
            self.assertTrue(self.before(*fork, listed=True))
        self.assertTrue(self.before("round-check", 50, listed=True))
        self.assertFalse(self.before("older-code", 1000, True, listed=True))


if __name__ == "__main__":
    unittest.main()
