"""A new launch behind the first can catch a promotion during its very first poll."""

import fcntl
import os
import sys
import unittest
from unittest.mock import patch

from test_capacity_resume_owner import BASE, Replaced, ResumeSandbox
from fixtures.clock import Clock
from agentkit import config, gate, handback, history, record, run, waiter


class FirstTransfer(ResumeSandbox):
    def setUp(self):
        super().setUp()
        self.target = self.receipt("acme")
        with record.record(self.target) as state:
            state.pop("resume_from")
        history.start_run("acme", repo="acme", started_at=BASE)
        self.enterContext(patch.dict(os.environ, {config.RUN_DIR_ENV: str(self.target)}))
        for key in (waiter.SLOT_WAIT_ENV, waiter.SLOT_LAUNCH_ENV, gate._CPU_RETRY_ENV):
            os.environ.pop(key, None)
        self.enterContext(patch.object(sys, "argv", ["ak", "run", "task.md"]))
        self.enterContext(patch.object(run, "_PICKUP_START", "rev1"))
        self.enterContext(patch.object(run, "installed_head", return_value="rev1"))
        self.enterContext(patch.object(gate, "SLOT_POLL", 30.0))
        self.announce = self.enterContext(patch.object(handback, "redress_seat"))
        self.elapsed = 0
        self.clock = Clock(self.sleep)
        # Second in a pair at BASE + 5 has a full poll until its scheduled read.
        self.clock.time = lambda: BASE + 5 + self.elapsed
        self.clock.monotonic = lambda: 100.0 + self.elapsed
        for module in (gate, waiter, history):
            self.enterContext(patch.object(module, "time", self.clock))
        self.events = []

    def sleep(self, delay):
        self.events.append(("sleep", delay))
        self.elapsed += delay
        self.assertLessEqual(self.elapsed, 65)

    def promote(self, delay):
        self.sleep(delay)
        with record.record(self.first) as state:
            state.update(state="pass", slot_waiting=False)
        gate._save_queue(0, ["acme"])

    def test_normal_launch_transfers_before_sleep_and_returns_on_first_probe(self):
        self.first = self.receipt("first", queued_at=BASE - 10)

        def replace(_, argv):
            self.events.append(("exec", argv))
            raise Replaced

        self.enterContext(patch.object(os, "execv", replace))
        with self.assertRaises(Replaced), run.run_slot(self.target):
            self.fail("admitted out of turn")
        self.assertEqual([event for event, _ in self.events], ["exec"])
        argv = self.events[0][1]
        self.assertEqual(argv[1:4], ["-I", "-S", waiter.__file__])
        self.assertEqual(gate.slot_queue()[:3], (BASE + 5, 0, ["first", "acme"]))
        self.announce.assert_called_once()
        queued = record.read_state(self.target)
        self.assertTrue(self.own.items() <= queued.items())
        self.assertEqual((queued["state"], queued["slot_waiting"], queued["slot_wait_kind"]),
                         ("queued", True, "count"))
        self.assertEqual(os.environ[waiter.SLOT_WAIT_ENV], f"{BASE + 5} 100.0")
        self.assertEqual(history.phases("acme"), [])

        self.clock.sleep = self.promote
        with self.assertRaises(Replaced):
            waiter.main(argv[4:])
        self.assertEqual(self.events[1:], [("sleep", 6), ("exec", [
            sys.executable, str(config.REPO / "bin" / "ak"), "run", "task.md"])])
        self.assertEqual(os.environ[waiter.SLOT_WAIT_ENV], f"{BASE + 5} 106.0")
        self.assertEqual(record.read_state(self.target), queued)
        self.elapsed += 2    # reentry also belongs to this wait
        with run.run_slot(self.target):
            admitted = record.read_state(self.target)
        self.assertTrue(self.own.items() <= admitted.items())
        self.assertEqual((admitted["state"], admitted["slot_waiting"], admitted["queued_at"],
                          admitted["slot_started_at"]), ("running", False, BASE, BASE + 13))
        self.assertEqual((self.target / "log.txt").read_text(), "waited 0 min for a slot (count)\n")
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 8)
        self.assertEqual(history.phases("acme"), [
            {"phase": "slot wait", "started_at": BASE + 5, "ended_at": BASE + 13}])

    def test_failed_exec_counts_the_attempt_and_falls_back_to_a_full_poll(self):
        self.first = self.receipt("first", queued_at=BASE - 10)
        self.clock.sleep = self.promote

        def fail(_, argv):
            self.events.append(("exec", argv[3]))
            self.elapsed += 2
            raise OSError

        with patch.object(os, "execv", fail), run.run_slot(self.target):
            self.assertEqual(record.read_state(self.target)["state"], "running")
        self.assertEqual(self.events, [("exec", waiter.__file__), ("sleep", 30)])
        self.assertNotIn(waiter.SLOT_WAIT_ENV, os.environ)
        self.assertNotIn(waiter.SLOT_LAUNCH_ENV, os.environ)
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 32)

    def test_offer_outside_both_locks_keeps_the_cursor_from_a_front_pickup(self):
        self.first = self.receipt("first", queued_at=BASE - 10)
        self.clock.sleep = self.promote
        os.environ[gate._CPU_RETRY_ENV] = f"acme {os.getpid()} 98 {BASE} 98"

        def decline(cursor):
            for path in (config.RUNS / ".slots.lock", self.target / record.RECOVERY_LOCK):
                with path.open() as probe:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.events.append(("offer", cursor))
            return False

        gate.wait_for_slot(self.target, between=decline)
        self.assertEqual(self.events, [("offer", (BASE, 98)), ("sleep", 30), ("offer", None)])
        self.assertEqual(history.get("acme")["slot_wait_seconds"], 32)

    def test_return_still_behind_gets_only_one_offer_before_sleep(self):
        self.first = self.receipt("first", queued_at=BASE - 10)
        self.clock.sleep = self.promote
        gate._save_queue(0, ["first", "acme"])
        os.environ[waiter.SLOT_WAIT_ENV] = f"{BASE} 99"
        gate.wait_for_slot(self.target, between=lambda cursor: self.events.append(("offer", cursor)))
        self.assertEqual(self.events, [("offer", (BASE, 99)), ("sleep", 30), ("offer", None)])
        self.announce.assert_called_once()    # admission only

    def expect_full_poll(self, *, between=True):
        def stop(delay):
            self.assertEqual(delay, 30)
            raise Replaced

        self.clock.sleep = stop
        with self.assertRaises(Replaced):
            gate.wait_for_slot(self.target, between=self.fail if between else None)

    def test_no_callback(self):
        self.receipt("first", queued_at=BASE - 10)
        self.expect_full_poll(between=False)

    def test_unverified_birth(self):
        self.receipt("first", queued_at=BASE - 10)
        with record.record(self.target) as state:
            state["process_identity"] = None
        self.expect_full_poll()

    def test_count_refusal_at_the_head(self):
        self.receipt("holder", state="running", **self.other_owner)
        self.expect_full_poll()
        self.assertEqual(gate.slot_queue()[1:3], (1, ["acme"]))

    def test_queue_went_stale_during_announcement(self):
        self.receipt("first", queued_at=BASE - 10)
        self.announce.side_effect = lambda _: setattr(self, "elapsed", 60)
        self.expect_full_poll()

    def test_memory_refusal_even_if_someone_moves_ahead_during_announcement(self):
        os.environ["AK_MIN_FREE_MB"] = "8192"
        self.announce.side_effect = lambda _: gate._save_queue(0, ["first", "acme"])
        self.expect_full_poll()
        self.assertEqual(record.read_state(self.target)["slot_wait_kind"], "memory")

    def test_steady_readings_keep_the_parent_count_for_history_only(self):
        os.environ["AK_MAX_RUNS"] = "3"
        self.enterContext(patch.object(history, "recent_peak_rss_mb", return_value=None))
        leader = self.receipt("leader", queued_at=BASE - 10)
        with gate.admission(self.target), record.record(self.target) as state:
            self.assertFalse(gate.claim_slot(state, 3, launch=True))
            self.assertEqual(state["slot_wait_kind"], "count")
        with gate.admission(leader), record.record(leader) as state:
            self.assertTrue(gate.claim_slot(state, 3))

        def move_ahead(_):
            queued = record.read_state(self.target)
            self.assertEqual(queued["slot_wait_kind"], "count")
            self.assertTrue(queued["slot_wait_reason"].startswith("waiting for steady readings"))
            gate._save_queue(1, ["priority", "acme"])

        self.announce.side_effect = move_ahead
        self.expect_full_poll()


if __name__ == "__main__":
    unittest.main()
