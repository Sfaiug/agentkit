"""Lander verdicts admit woken members ahead of ordinary work, with land before fix."""

from contextlib import ExitStack, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, handback, host, land, record, run

READINGS = {"free_mb": 4096, "mem_total_mb": 16384, "cpus": 8, "load": 41,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}


class WokenMemberAdmission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-woken-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(config, "HOME", self.root))
        self.stack.enter_context(patch.object(config, "RUNS", self.root / "runs"))
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "AK_MAX_RUNS": "1", "AK_MIN_FREE_MB": "3072"}))
        os.environ.pop("AK_MAX_LOAD", None)
        self.stack.enter_context(patch.object(record, "process_owner", return_value={
            "pid": os.getpid(), "process_identity": {"boot": "test", "ticks": 1}}))
        self.stack.enter_context(patch.object(
            record, "process_active", side_effect=lambda state: state.get("state") == "running"))
        self.stack.enter_context(patch.object(land, "start_line", return_value=False))
        self.stack.enter_context(patch.object(host, "host_readings", return_value=READINGS))
        self.stack.enter_context(patch.object(run, "redress_seat"))
        self.stack.enter_context(patch.object(handback, "redress_seat"))
        # order, not pace: no poll's pause after each start
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", 0))

    def receipt(self, name, queued_at, verdict=None, word="queued", seat=None):
        directory = config.RUNS / name
        directory.mkdir(parents=True)
        state = {"run_id": name, "state": word, "run_depth": 0,
                 "started_at": queued_at, "queued_at": queued_at,
                 "slot_waiting": word == "queued", "verdict": None,
                 **record.process_owner()}
        if seat:
            state["launched_session"] = seat
        if verdict:
            state["waiting_on"] = {"line": "land-acme.lock", "joined": 1,
                                   verdict: "tree" if verdict == "land" else
                                   {"line": "suite failed", "log": "lander.log"}}
            if word == "queued":
                state["resume_from"] = "waiting"
        record.save_state(directory, state)
        (directory / "log.txt").touch()
        return directory

    def claim(self, directory, readings=READINGS, *, launch=False):
        with gate.slot_lock():
            state = record.read_state(directory)
            admitted = gate.claim_slot(state, readings, launch=launch)
            record.save_state(directory, state)
        return admitted

    def clock(self):
        os.environ["AK_MAX_LOAD"] = "8"
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", 30))
        # A measured peak lets the next run start within a poll of the last admission.
        self.stack.enter_context(patch.object(gate.history, "recent_peak_rss_mb", return_value=1))
        clock = self.stack.enter_context(patch.object(gate, "time"))
        clock.time.return_value = 1000
        return clock.time

    def test_green_leaves_the_waiting_head_and_its_pace_intact(self):
        now = self.clock()
        pending = [self.receipt(name, at, seat="acme")
                   for at, name in enumerate(("one", "two", "three"), 1)]
        took = []
        for polls, extra in ((1, 7), (4, 13), (42, 9)):
            head = pending.pop(0)
            since = now()
            self.assertFalse(self.claim(head))
            for poll in range(polls):
                now.return_value += 30
                self.assertFalse(self.claim(head))
                seat = "docs" if poll % 2 else "acme"
                green = self.receipt(f"green-{now()}", now(), "land", seat=seat)
                self.assertTrue(self.claim(green))
                at, running, queue, start, pace, turns, last = gate.slot_queue()
                self.assertEqual((at, running, last), (now(), 1, now()))
                self.assertEqual(queue, [path.name for path in [head, *pending]])
                self.assertEqual((start, pace), (since, took))
                (count, batch), = turns.values()
                self.assertEqual(count, len(took))
                self.assertCountEqual(batch, queue)
                with record.record(green) as state:
                    state["state"] = "pass"
            now.return_value += extra
            self.assertTrue(self.claim(head, dict(READINGS, load=1)))
            took.append(polls * 30 + extra)
            self.assertEqual(gate.slot_queue()[4], took)
            with record.record(head) as state:
                state["state"] = "pass"

    def test_a_green_behind_a_first_seat_times_only_its_wait_at_the_front(self):
        now = self.clock()
        config.save_session(config.load(), "docs", "opus", ["opus"])
        config.set_seat_first("docs", True)
        first = self.receipt("first", 1, seat="docs")
        green = self.receipt("green", 2, "land", seat="acme")
        self.assertFalse(self.claim(green))
        self.assertEqual(gate.slot_queue()[1:5], (0, ["first", "green"], now(), []))
        now.return_value += 17
        self.assertTrue(self.claim(first, dict(READINGS, load=1)))
        since = now()
        now.return_value += 23
        self.assertTrue(self.claim(self.receipt("later", 3, "land", seat="acme")))
        self.assertEqual(gate.slot_queue()[1:5], (2, ["green"], since, [17]))
        self.assertEqual(list(gate.slot_queue()[5].values()), [(1, ("green",))])
        now.return_value += 19
        self.assertTrue(self.claim(green))
        self.assertEqual(gate.slot_queue()[1:5], (3, [], now(), [17, 42]))

    def test_a_deferred_green_queues_and_bypasses_cannot_revive_an_old_wait(self):
        now = self.clock()
        head = self.receipt("head", 1)
        self.receipt("next", 2)
        self.assertFalse(self.claim(head))
        now.return_value += 30
        green = self.receipt("green", 3, "land")
        self.assertFalse(self.claim(green, launch=True))
        self.assertEqual(gate.slot_queue()[1:5], (0, ["green", "head", "next"], now(), []))
        now.return_value += 10
        self.assertTrue(self.claim(green))
        self.assertEqual(gate.slot_queue()[1:5], (1, ["head", "next"], now(), [10]))
        (head / "run.json").unlink()
        for gap in (30, 120):     # first the head disappears, then four polls are missed
            now.return_value += gap
            self.assertTrue(self.claim(self.receipt(f"green-{gap}", now(), "land")))
            self.assertEqual(gate.slot_queue()[2:5], (["next"], now(), [10]))

    def test_woken_members_pass_queue_and_load_gate(self):
        self.stack.enter_context(patch.dict(os.environ, {"AK_MAX_LOAD": "8"}))
        self.receipt("holder", 1, word="running")
        ordinary = self.receipt("ordinary", 10)
        later = self.receipt("later", 20)
        self.assertFalse(self.claim(ordinary))
        self.assertEqual(record.read_state(ordinary)["slot_wait_kind"], "load")
        self.assertFalse(self.claim(later))
        self.assertEqual(record.read_state(later)["slot_wait_kind"], "count")

        for verdict in ("land", "fix"):
            with self.subTest(verdict=verdict):
                directory = self.receipt(verdict, 30, verdict, word="waiting")
                waiting = record.read_state(directory)["waiting_on"]
                # A broken priority must fail instead of polling forever.
                with redirect_stdout(StringIO()), patch.object(
                        run.time, "sleep", side_effect=[None, AssertionError("not admitted")]):
                    state = gate.wait_for_slot(directory)
                self.assertEqual(state["state"], "running")
                self.assertGreater(state["queued_at"], 20)
                self.assertEqual(state["waiting_on"], waiting)
                self.assertNotIn("first", record.read_state(directory))
                self.assertFalse(self.claim(ordinary))
                self.assertEqual(record.read_state(ordinary)["slot_wait_kind"], "load")

    def test_land_is_admitted_before_earlier_fix(self):
        self.receipt("holder", 1, word="running")
        fix = self.receipt("fix", 10, "fix")
        green = self.receipt("green", 20, "land")
        self.assertLess(gate.slot_order(record.read_state(green)),
                        gate.slot_order(record.read_state(fix)))
        self.assertEqual(gate.slot_note(record.read_state(fix)), "waiting for a slot · 1 ahead")
        self.assertFalse(self.claim(fix))
        self.assertEqual(record.read_state(fix)["slot_wait_kind"], "count")
        self.assertTrue(self.claim(green))
        self.assertTrue(self.claim(fix))

    def test_a_failed_pr_check_keeping_its_land_verdict_waits_behind_a_green_delivery(self):
        self.receipt("holder", 1, word="running")
        failed = self.receipt("failed-pr-check", 10, "land")
        with record.record(failed) as state:
            state["waiting_on"]["fix"] = {"line": "required checks failed: suite", "log": "pr.log"}
        green = self.receipt("green", 20, "land")
        self.assertLess(gate.slot_order(record.read_state(green)),
                        gate.slot_order(record.read_state(failed)))
        self.assertTrue(self.claim(green))

    def test_memory_gates_hold_a_fix_and_never_a_green_delivery(self):
        short = ({**READINGS, "free_mb": 1024}, {**READINGS, "unit_memory_current_mb": 901},
                 {**READINGS, "slice_memory_pressure": 60})
        with patch.dict(os.environ, {"AK_MAX_LOAD": "8"}):
            fix = self.receipt("fix", 10, "fix")
            for readings, kind in zip(short, ("memory", "unit memory", "unit memory")):
                self.assertFalse(self.claim(fix, readings=readings))
                self.assertEqual(record.read_state(fix)["slot_wait_kind"], kind)
            self.assertTrue(self.claim(fix))
            # A green delivery merges a tree the line checked: in at its first look, short or not.
            for index, readings in enumerate(short):
                with self.subTest(readings=readings):
                    self.assertTrue(self.claim(self.receipt(f"green-{index}", 20, "land"),
                                               readings=readings))

    def test_consuming_verdict_removes_priority(self):
        ordinary = self.receipt("ordinary", 10)
        for verdict in ("land", "fix"):
            with self.subTest(verdict=verdict):
                directory = self.receipt(verdict, 20, verdict)
                state = record.read_state(directory)
                self.assertLess(gate.slot_order(state), gate.slot_order(record.read_state(ordinary)))
                state["waiting_on"].pop(verdict)
                record.save_state(directory, state)
                self.assertGreater(gate.slot_order(state), gate.slot_order(record.read_state(ordinary)))
                self.assertFalse(self.claim(directory))
                self.assertEqual(record.read_state(directory)["slot_wait_kind"], "count")


if __name__ == "__main__":
    unittest.main()
