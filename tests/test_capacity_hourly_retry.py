"""A sleeping model retry gives up its slot, then waits its turn again."""

from concurrent.futures import Future
import os
import time
import unittest
from unittest.mock import patch

from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import beside_review, config, gate, history, host, record, run, transitions, turns, update, waiter, watch


class HourlyRetry(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, AK_MAX_RUNS="1", AK_MIN_FREE_MB="0", AK_MAX_LOAD="0"))
        self.enterContext(patch.object(history, "recent_peak_rss_mb", return_value=100))
        self.enterContext(patch.object(gate, "time", Clock(self.fail)))
        self.places = []
        self.run_dir = self.admit("acme", step="reviewer", review_pending={"round": 1, "since": "first"},
                                  review_session="session", rounds=2, worktree=str(self.root / "tree"))
        self.receipt = self.run_dir / "run.json"
        self.out = self.run_dir / "round-1" / "reviewer"
        history.open_step(self.run_dir.name, "reviewer")
        self.addCleanup(history.close_step, self.run_dir.name)
        self.before = record.read_state(self.run_dir)

    def queue(self, name, **details):
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "log.txt").touch()
        record.save_state(directory, dict(run_id=name, state="queued", slot_waiting=True,
                                          queued_at=time.time(), **record.process_owner(), **details))
        return directory

    def admit(self, name, **details):
        directory = self.queue(name, **details)
        gate.wait_for_slot(directory)
        return directory

    def note_place(self, delay):
        state = record.read_state(self.run_dir)
        self.assertEqual(watch.loop_wait(state), time.time() + delay)
        self.places.append(gate.slot_place(state))

    def retry(self, sleep):
        with patch.object(turns, "time", Clock(sleep)):
            turns.transient_wait(self.out, turns.TRANSIENT_HOURLY)

    def rejoin(self, on_sleep):
        self.elapsed, self.sleeps, self.attempts = 0, [], []
        admission = gate.admission

        def backoff(delay):
            self.peer = self.queue("peer")
            time.time.return_value += delay

        def sleep(delay):
            self.sleeps.append(delay)
            self.elapsed += delay
            self.assertLessEqual(self.elapsed, 60)
            time.time.return_value += delay
            on_sleep(self.elapsed)

        def attempt(directory):
            if directory == self.run_dir:
                self.attempts.append(self.elapsed)
            return admission(directory)

        history.start_run(self.run_dir.name, repo="acme")
        gate.time.sleep = sleep
        gate.time.monotonic = lambda: 100 + self.elapsed
        with patch.object(gate, "SLOT_POLL", 30), patch.object(waiter, "time", gate.time), \
                patch.object(gate, "admission", attempt):
            self.retry(backoff)
        self.assertEqual(gate.slot_place(record.read_state(self.run_dir)), "holding")
        self.assertEqual(history.get(self.run_dir.name)["slot_wait_seconds"], self.elapsed)
        self.assertEqual(history.close_step(self.run_dir.name), "reviewer")

    def test_a_retry_rejoins_on_promotion(self):
        def promote(_):
            self.assertEqual(gate.slot_queue()[2], ["peer", "acme"])
            time.time.return_value += 10    # a wall clock correction is no time waited
            gate.wait_for_slot(self.peer)
            self.assertEqual(gate.slot_queue()[2], ["acme"])

        self.rejoin(promote)
        self.assertEqual(self.attempts, [0, 6])

    def test_invalid_polls_reach_the_timer_before_another_admission(self):
        def backoff(delay):
            time.time.return_value += delay

        for i in range(waiter.PROBE_PARTS):
            self.queue(f"peer-{i}")
        for poll in (-1, 0, float("nan"), float("inf")):
            record.save_state(self.run_dir, self.before)
            with self.subTest(poll=poll), patch.object(gate, "SLOT_POLL", poll), \
                    patch.object(waiter, "time", gate.time), \
                    patch.object(gate.time, "sleep", side_effect=RuntimeError) as sleep, \
                    patch.object(gate, "count_wait", side_effect=AssertionError("no sleep")):
                with self.assertRaises(RuntimeError):
                    self.retry(backoff)
                sleep.assert_called_once_with(poll)

    def test_memory_refusal_after_promotion_keeps_the_poll_deadline(self):
        def promote(elapsed):
            if elapsed == 6:
                gate.wait_for_slot(self.peer)
                os.environ["AK_MIN_FREE_MB"] = "99999"
            else:
                self.assertEqual(record.read_state(self.run_dir)["slot_wait_kind"], "memory")
                os.environ["AK_MIN_FREE_MB"] = "0"

        self.rejoin(promote)
        self.assertEqual(self.attempts, [0, 6, 30])

    def test_an_older_arrival_can_take_the_lead_again(self):
        behind = gate.behind_first

        def promote(elapsed):
            if elapsed == 6:
                gate.wait_for_slot(self.peer)
                for name in ("early", "older"):
                    with record.record(self.queue(name)) as state:
                        state["queued_at"] = self.before["slot_started_at"]

        def handoff(run_id):
            ahead = behind(run_id)
            if self.elapsed == 30:    # both go in just after this read skipped a poll
                gate.wait_for_slot(config.RUNS / "early")
                gate.wait_for_slot(config.RUNS / "older")
            return ahead

        with patch.object(gate, "behind_first", handoff):
            self.rejoin(promote)
        self.assertEqual(self.sleeps, [6, 24, 12])
        self.assertEqual(self.attempts, [0, 6, 42])

    def test_only_a_fresh_positive_promotion_can_wake_a_retry(self):
        def damage(elapsed):
            queue = config.RUNS / ".slots.queue"
            if elapsed == 6:
                gate.wait_for_slot(self.peer)
                queue.unlink()
            elif elapsed == 12:
                queue.write_text("{")
            elif elapsed == 18:
                gate._save_queue(1, ["acme", "acme"])
            elif elapsed == 24:
                queue.write_text('{"at": 1, "queue": ["acme"]}')

        self.rejoin(damage)
        self.assertEqual(self.sleeps, [6] * 5)
        self.assertEqual(self.attempts, [0, 30])

    def test_a_replaced_retry_cannot_count_or_claim_on_promotion(self):
        def replace(_):
            gate.wait_for_slot(self.peer)
            self.change(pid=os.getpid() + 1)

        with self.assertRaises(record.StopRequested):
            self.rejoin(replace)
        self.assertEqual(self.sleeps, [6])
        self.assertEqual(self.attempts, [0])
        self.assertEqual(history.get(self.run_dir.name)["slot_wait_seconds"], 0)
        self.assertEqual(record.read_state(self.run_dir)["pid"], os.getpid() + 1)

    def test_peer_takes_slot_and_wake_waits_for_peer(self):
        wake = time.time() + turns.TRANSIENT_HOURLY

        def sleep(delay):
            self.assertEqual(delay, turns.TRANSIENT_HOURLY)
            state = record.read_state(self.run_dir)
            self.assertIsNone(gate.slot_place(state))
            self.assertTrue(transitions.unfinished(state))
            self.assertIn("retry", gate.slot_note(state))
            self.assertEqual(watch.loop_wait(state), wake)
            self.assertIsNone(history.close_step(self.run_dir.name))
            self.peer = self.admit("peer")
            os.environ["AK_MIN_FREE_MB"] = "99999"
            self.change(process_identity=dict(state["process_identity"], started_at=1234))
            time.time.return_value += delay
            self.assertIsNone(gate.slot_place(record.read_state(self.run_dir)))

        def poll(delay):
            self.assertEqual(delay, gate.SLOT_POLL)
            state = record.read_state(self.run_dir)
            self.assertEqual(gate.slot_place(state), "waiting")
            self.assertEqual(state["queued_at"], wake)
            self.assertEqual(state["slot_started_at"], self.before["slot_started_at"])
            self.assertEqual(gate.slot_queue()[1:3], (1, [self.run_dir.name]))
            self.assertEqual(watch.loop_wait(state), wake)
            self.assertIsNone(history.close_step(self.run_dir.name))
            time.time.return_value += delay
            with record.record(self.peer) as other:
                other["state"] = "pass"
            os.environ["AK_MIN_FREE_MB"] = "0"
            self.enterContext(patch.object(update, "first_place", return_value=True))

        with run.run_slot(self.run_dir), patch.object(host, "process_identity", return_value=None), \
                patch.object(gate.time, "sleep", side_effect=poll) as waited:
            self.retry(sleep)
        waited.assert_called_once()
        after = record.read_state(self.run_dir)
        self.assertEqual(gate.slot_place(after), "holding")
        self.assertEqual(history.close_step(self.run_dir.name), "reviewer")
        for key in ("step", "review_pending", "review_session", "rounds", "worktree"):
            self.assertEqual(after[key], self.before[key])

    def change(self, **fields):
        record.save_state(self.run_dir, {**record.read_state(self.run_dir), **fields})

    def test_lost_owner_never_rejoins(self):
        other = dict(self.before["process_identity"], ticks=-1)
        with patch.object(host, "process_identity", return_value=None), self.assertRaises(record.StopRequested):
            self.retry(lambda _: self.change(process_identity=other))
        self.assertFalse(record.read_state(self.run_dir)["slot_waiting"])
        self.assertIsNone(history.close_step(self.run_dir.name))

    def test_stop_while_queued_stands(self):
        gate.time.sleep = lambda _: self.change(state="stopped", slot_waiting=False)
        with self.assertRaises(record.StopRequested):
            self.retry(lambda _: (self.admit("peer"), os.environ.update(AK_MIN_FREE_MB="99999")))
        self.assertEqual(record.read_state(self.run_dir)["state"], "stopped")
        self.assertIsNone(history.close_step(self.run_dir.name))

    def test_a_missing_receipt_is_never_recreated_on_wake(self):
        with self.assertRaises(record.StopRequested):
            self.retry(lambda _: self.receipt.unlink())
        self.assertFalse(self.receipt.exists())

    def test_retry_cannot_release_or_claim_a_replaced_or_missing_receipt(self):
        def replace_before_lock(*held):
            nonlocal replacement
            if change is None:
                self.receipt.unlink()
            else:
                self.change(**change)
                replacement = self.receipt.read_bytes()
            return lock(*held)

        def review():
            with patch.object(gate, hook, replace_before_lock):
                self.retry(self.fail if hook == "slot_lock" else lambda _: None)
            self.fail("obsolete review resumed")

        changes = [dict(process_identity={"boot": "other", "ticks": 1}),
                   dict(process_identity="invalid"), dict(state="pass", pid=None), dict(pid=os.getpid() + 1),
                   dict(transient_wait={"until": 12345, "pid": os.getpid()}), None]
        queued = [*changes, dict(state="running", slot_waiting=False), dict(transient_wait=None)]
        for hook, variants in (("slot_lock", changes), ("admission", queued)):
            lock = getattr(gate, hook)
            for change in variants:
                with self.subTest(hook=hook, change=change):
                    record.save_state(self.run_dir, self.before)
                    history.open_step(self.run_dir.name, "reviewer")
                    replacement = None
                    with patch.object(history, "open_step") as reopen:
                        self.assertEqual(run.drive(self.cfg, self.run_dir, {}, self.fail, job=review), 1)
                    reopen.assert_not_called()
                    self.assertEqual(self.receipt.read_bytes() if self.receipt.exists() else None, replacement)

    def test_a_failed_marker_or_release_still_sleeps_and_checks_which_write_landed(self):
        flush = record.Record.flush

        def faulty(state):
            if state == state.written or state["state"] != target or state["slot_waiting"]:
                return flush(state)
            if written:
                flush(state)
            self.change(thawed_at=time.time())
            raise OSError("write failed")

        for written in (False, True):
            for target in ("running", "queued"):
                record.save_state(self.run_dir, self.before)
                with run.run_slot(self.run_dir), patch.object(record.Record, "flush", faulty):
                    self.retry(self.note_place)
                after = record.read_state(self.run_dir)
                self.assertEqual((gate.slot_place(after), after["thawed_at"]), ("holding", time.time()))
        self.assertEqual(self.places, [None, "holding", None, None])

    def test_only_the_ordinary_top_level_owner_can_release(self):
        for change in (dict(run_depth=1), dict(first=True), dict(landing=True),
                       dict(waiting_on={"land": {}}), dict(process_identity=None),
                       dict(pid=os.getpid() + 1), dict(slot_started_at=None)):
            with self.subTest(change=change):
                record.save_state(self.run_dir, {**self.before, **change})
                self.retry(lambda _: self.assertEqual(record.read_state(self.run_dir)["state"], "running"))

    def test_only_a_finished_proof_can_give_up_the_slot(self):
        proof = Future()
        with patch.object(beside_review.ThreadPoolExecutor, "submit", return_value=proof), \
                beside_review.check("proof", lambda: None) as start:
            self.retry(self.note_place)
            join = start()
            self.retry(self.note_place)
            proof.set_running_or_notify_cancel()
            self.retry(self.note_place)
            proof.set_result("done")
            self.retry(self.note_place)
            self.assertEqual(join(), "done")
        self.assertEqual(self.places, ["holding", "holding", "holding", None])

    def test_each_model_backoff_frees_the_slot_and_rejoins(self):
        for delay in turns.TRANSIENT_BACKOFF:
            with self.subTest(delay=delay), patch.object(turns, "time", Clock(self.note_place)):
                turns.transient_wait(self.out, delay)
                self.assertIsNone(self.places[-1])
                self.assertEqual(gate.slot_place(record.read_state(self.run_dir)), "holding")

    def test_swap_polls_and_non_model_waits_keep_the_slot(self):
        with patch.object(turns, "time", Clock(self.note_place)):
            turns.transient_wait(self.out, turns.SWAP_POLL)
            turns.run_wait(self.run_dir, turns.TRANSIENT_HOURLY)
        self.assertEqual(self.places, ["holding", "holding"])


if __name__ == "__main__":
    unittest.main()
