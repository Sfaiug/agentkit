"""A queued run's wait line counts only the runs queued ahead of it, and says when the limit is full."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, gc, host  # noqa: E402


class SlotNoteAhead(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AK_MAX_RUNS": "4"})
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-slot-note-", dir=REPO)
        self.addCleanup(temp.cleanup)
        runs = patch.object(config, "RUNS", Path(temp.name))
        runs.start()
        self.addCleanup(runs.stop)

    def lines(self, running, ahead, first=False):
        """(claim_slot's saved line, slot_note's own line) for the same counts."""
        state = {"run_id": "r", "run_depth": 0, "first": first}
        with patch.object(gate, "_slot_census", return_value=([{}] * running, ahead, [], {})), \
                patch.object(host, "host_readings", side_effect=AssertionError("must not read")):
            self.assertFalse(gate.claim_slot(state))
            return state["slot_wait_reason"], gate.slot_note({"run_id": "r", "first": first})

    def test_free_limit_counts_only_the_queue(self):
        line = "waiting for a slot · 1 ahead"
        self.assertEqual(self.lines(2, 1), (line, line))

    def test_first_run_reads_as_before(self):
        line = "waiting for a slot · 1 ahead"
        self.assertEqual(self.lines(4, 1, first=True), (line, line))

    def test_first_place_drops_the_old_count(self):
        state = {"run_id": "fix-api", "slot_wait_kind": "count",
                 "slot_wait_reason": gate.slot_line(3)}
        gate._save_queue(2, ["fix-search", "fix-api"])
        self.assertEqual(gate.slot_note(state), gate.slot_line(1))
        gate._save_queue(3, ["fix-api"])
        self.assertEqual(gate.slot_note(state), gate.slot_line(0))
        paused = {**state, "slot_wait_kind": "paused", "slot_wait_reason": gate.slot_line(None)}
        self.assertEqual(gate.slot_note(paused), gate.slot_line(0))
        # A thread limit also records a count wait, and needs a confirmed head poll.
        reasons = ("waiting for thread slots · 0 left", "waiting for steady readings · 8 G free")
        for reason in reasons:
            self.assertEqual(gate.slot_note({**state, "slot_wait_reason": reason}), gate.slot_line(0))
        thread_state = {"run_id": "fix-api", "run_depth": 0, "state": "queued", "slot_waiting": True}
        readings = {"free_mb": 16384, "mem_total_mb": 16384, "cpus": 8, "load": 0,
                    "task_room": (0, 2, [(10, [0])])}
        with patch.object(gate, "_slot_census", return_value=([{"run_id": "busy"}], 0, ["fix-api"], {})), \
                patch.object(gc, "disk_short", return_value=None), \
                patch.object(gate, "resource_limits", return_value=(0, 0)), \
                patch.object(config, "max_load_is_set", return_value=False), \
                patch.object(gate.history, "recent_peak_rss_mb", return_value=None):
            self.assertFalse(gate.claim_slot(thread_state, readings=readings))
        self.assertEqual(gate.slot_note(thread_state), reasons[0])
        gate._save_queue(3, ["fix-api"], poller="fix-api")
        for reason in reasons:
            self.assertEqual(gate.slot_note({**state, "slot_wait_reason": reason}), reason)
        gate._save_queue(3, [])
        self.assertEqual(gate.slot_note(state), gate.slot_line(3))
        self.assertEqual(gate.slot_note(paused), gate.slot_line(None))


if __name__ == "__main__":
    unittest.main()
