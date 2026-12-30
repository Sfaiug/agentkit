"""A sleeping model retry gives up its slot, then waits its turn again."""

from concurrent.futures import Future
from contextlib import closing, contextmanager
import fcntl
import json
import os
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

from fixtures.clock import Clock
from fixtures.sandbox import Sandbox
from agentkit import (beside_review, config, gate, history, host, launch_memory, memory_comparison,
                      memory_forecast, orch, record, run, transitions, turns, update, waiter, watch)

_RECENT_PEAK = history.recent_peak_rss_mb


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

    def rejoin(self, on_sleep, *, first=False):
        self.elapsed, self.sleeps, self.attempts = 0, [], []
        admission = gate.admission

        def backoff(delay):
            self.assertEqual(delay, turns.TRANSIENT_HOURLY)
            self.assertIsNone(gate.slot_place(record.read_state(self.run_dir)))
            if not first:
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

    def rejoin_on_cpu(self, *, cpus=2, idle_ticks=0, builders=(1, 2), on_sleep=None):
        readings = host.host_readings.return_value
        readings.update(cpus=cpus, building_cpu_used=1, building_cpu_waited=2)

        def unlocked():
            for path in (config.RUNS / ".slots.lock", self.run_dir / record.RECOVERY_LOCK):
                with path.open() as probe:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def idle():
            unlocked()
            return host.IdleReading(int(self.elapsed * 10**9), int(self.elapsed * idle_ticks), 100)

        def building(_, *, during):
            unlocked()
            during()
            return builders

        def sleep(elapsed):
            readings["building_cpu_waited"] = 0
            if on_sleep:
                on_sleep(elapsed)

        with patch.object(host, "idle_reading", idle), patch.object(host, "building_cpu", building):
            self.rejoin(sleep, first=True)

    def test_cpu_relief_while_first_after_backoff(self):
        self.rejoin_on_cpu(builders=(1, 0))
        self.assertEqual(self.attempts, [0, 6])

    def test_host_idle_while_first_after_backoff(self):
        self.rejoin_on_cpu(cpus=64, idle_ticks=640)
        self.assertEqual(self.attempts, [0, 6])

    def test_busy_builders_and_host_wait_the_full_poll(self):
        self.rejoin_on_cpu()
        self.assertEqual(self.sleeps, [6] * 5)
        self.assertEqual(self.attempts, [0, 30])

    def test_a_second_cpu_refusal_keeps_the_deadline(self):
        def pressure(elapsed):
            host.host_readings.return_value["building_cpu_waited"] = 2 if elapsed < 30 else 0

        self.rejoin_on_cpu(builders=(1, 0), on_sleep=pressure)
        self.assertEqual(self.attempts, [0, 6, 30])
        self.assertEqual(self.sleeps, [6, 24])

    def test_cpu_relief_still_checks_memory_and_keeps_the_deadline(self):
        def memory(elapsed):
            os.environ["AK_MIN_FREE_MB"] = "99999" if elapsed < 30 else "0"

        self.rejoin_on_cpu(builders=(1, 0), on_sleep=memory)
        self.assertEqual(self.attempts, [0, 6, 30])
        with closing(sqlite3.connect(history.path())) as db:
            waits = db.execute("SELECT wait_kind, ended_at-started_at FROM phases "
                               "WHERE run_id=? AND phase='slot wait' ORDER BY started_at", (self.run_dir.name,))
            self.assertEqual(list(waits), [("cpu", 6), ("memory", 24)])

    def test_cpu_relief_after_losing_first_place_keeps_the_deadline(self):
        def move(elapsed):
            gate._save_queue(0, ["peer", "acme"] if elapsed == 6 else ["acme"])

        self.rejoin_on_cpu(builders=(1, 0), on_sleep=move)
        self.assertEqual(self.sleeps, [6, 24])
        self.assertEqual(self.attempts, [0, 30])

    def test_a_replaced_retry_cannot_count_or_claim_on_cpu_relief(self):
        with self.assertRaises(record.StopRequested):
            self.rejoin_on_cpu(builders=(1, 0), on_sleep=lambda _: self.change(pid=os.getpid() + 1))
        self.check_replaced_retry()

    def check_replaced_retry(self):
        self.assertEqual(self.sleeps, [6])
        self.assertEqual(self.attempts, [0])
        self.assertEqual(history.get(self.run_dir.name)["slot_wait_seconds"], 0)
        self.assertEqual(record.read_state(self.run_dir)["pid"], os.getpid() + 1)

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
        self.check_replaced_retry()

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

    def test_slow_or_broken_display_never_delays_a_retrying_slot_refusal_or_admission(self):
        caller = threading.current_thread()
        start = threading.Thread.start

        for held in (False, True):
            with self.subTest(held=held):
                release = threading.Event()
                threads, targets, on_caller = [], [], []
                self.change(launched_session="acme")

                def track(thread):
                    threads.append(thread)
                    return start(thread)

                def display(*args, **_kw):
                    if args[0] == "run-shell":
                        targets.append(args[3])
                        if threading.current_thread() == caller:
                            on_caller.append(args)
                        else:
                            release.wait(5)
                    return 0, ""

                polled = []

                def backoff(delay):
                    if held:
                        os.environ["AK_MIN_FREE_MB"] = "99999"
                    time.time.return_value += delay

                def poll(delay):
                    polled.append(delay)
                    self.change(launched_session="build")
                    os.environ["AK_MIN_FREE_MB"] = "0"
                    time.time.return_value += delay

                with patch.object(threading.Thread, "start", track), \
                        patch.object(orch, "tmux_out", display), \
                        patch.object(gate.time, "sleep", side_effect=poll):
                    try:
                        self.retry(backoff)
                        self.assertEqual(gate.slot_place(record.read_state(self.run_dir)), "holding")
                        self.assertEqual(bool(polled), held)
                        self.assertEqual(on_caller, [])
                        self.assertEqual(len(threads), 4 if held else 3)
                    finally:
                        os.environ["AK_MIN_FREE_MB"] = "0"
                        release.set()
                        for thread in threads:
                            thread.join(5)
                self.assertEqual(len(targets), 4 if held else 3)
                self.assertIn("=build:" if held else "=acme:", targets)

        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            self.retry(lambda delay: setattr(time.time, "return_value", time.time.return_value + delay))
        self.assertEqual(gate.slot_place(record.read_state(self.run_dir)), "holding")

    def test_trial_prices_a_continuing_retry_as_growth(self):
        repo, pid, boot, ticks = "/home/fixture/team-a/acme", os.getpid(), "boot-a", 7
        cgroups, slice_dir = self.root / "cgroup", self.root / "cgroup/runs.slice"
        (self.root / "proc" / str(pid)).mkdir(parents=True)
        os.environ.pop("AK_CGROUP_ROOT", None)
        locked, real_lock, real_continuing = [False], gate.slot_lock, launch_memory.continuing

        @contextmanager
        def tracked_lock(*args, **kwargs):
            with real_lock(*args, **kwargs):
                locked[0] = True
                try:
                    yield
                finally:
                    locked[0] = False

        def check_unlocked(state):
            self.assertFalse(locked[0], "continuation check ran under slot_lock")
            return real_continuing(state)

        readings_box = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                        "unit_memory_current_mb": 400, "unit_memory_high_mb": 1000,
                        "slice_memory_pressure": 0}
        for ctx in (patch.object(host, "PROC", self.root / "proc"),
                    patch.object(host, "CGROUP_ROOT", cgroups),
                    patch.object(orch, "run_slice_cgroup", lambda: slice_dir),
                    patch.object(host, "boot_id", lambda: boot),
                    patch.object(host, "proc_stat", lambda _pid: host.ProcStat("S", 1, ticks, 0)),
                    patch.object(host, "process_identity",
                                 lambda _pid: {"boot": boot, "ticks": ticks, "started_at": 1.0}),
                    patch.object(host, "host_readings", side_effect=lambda **_kw: dict(readings_box)),
                    patch.object(history, "recent_peak_rss_mb", _RECENT_PEAK),
                    patch.object(gate, "SLOT_POLL", 30), patch.object(waiter, "time", gate.time),
                    patch.object(gate, "slot_lock", tracked_lock),
                    patch.object(launch_memory, "continuing", side_effect=check_unlocked)):
            self.enterContext(ctx)

        def mount_scope(name, held_mb=250):
            scope = slice_dir / name
            scope.mkdir(parents=True, exist_ok=True)
            (self.root / "proc" / str(pid) / "cgroup").write_text(f"0::/{scope.relative_to(cgroups)}\n")
            (scope / "memory.current").write_text(str(held_mb << 20))
            (scope / "memory.stat").write_text("inactive_file 0\nactive_file 0\n")
            (scope / "memory.swap.current").write_text("0")
            return scope

        def sql(query, params=()):
            with closing(sqlite3.connect(history.path())) as db, db:
                db.row_factory = sqlite3.Row
                return list(db.execute(query, params))

        now = time.time()

        def seed_growth():
            for i in range(4):
                sql("INSERT OR REPLACE INTO launch_memory VALUES (?, ?, ?, ?, 2, 'reviewer', 0, 100, 120)",
                    (f"hist-{i}", boot, now - 300, int((now - 100 + i) * 10**9)))

        sql(launch_memory.SCHEMA)
        for i in range(4):
            hid = f"hist-{i}"
            sql("INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                "VALUES (?, 'acme', 'pass', ?, 500)", (hid, now - 60))
            (config.RUNS / hid).mkdir()
            record.save_state(config.RUNS / hid, {"run_id": hid, "repo": repo, "state": "pass"})
            sql("INSERT INTO launch_memory VALUES (?, ?, ?, ?, 1, 'executor', 1, 100, 180)",
                (hid, boot, now - 300, int((now - 200 + i) * 10**9)))
        seed_growth()
        self.change(state="pass")

        rows = lambda: sql("SELECT * FROM memory_comparisons ORDER BY rowid")  # noqa: E731
        scope = mount_scope("agentkit-run-trial.scope")
        trial = self.admit("trial", repo=repo, scope="agentkit-run-trial", step="reviewer",
                           step_at=time.time(), review_pending={"round": 1, "since": "first"}, rounds=2)
        out = trial / "round-1" / "reviewer"
        initial, = rows()
        self.assertEqual((initial["admitted"], initial["trial_admitted"], initial["peak_mb"],
                          initial["trial_peak_mb"], initial["startup_mb"], json.loads(initial["starters"])),
                         (1, 1, 500, 281.25, 281.25, []))

        # Local launch records this process/scope; 250 MiB held is never subtracted from growth.
        launch_memory.launch(trial, "reviewer")

        def run_backoff(first_room, on_backoff=None, **extra_readings):
            def backoff(delay):
                self.assertEqual(delay, 60)
                self.assertIsNone(gate.slot_place(record.read_state(trial)))
                time.time.return_value += delay
                readings_box.update(unit_memory_current_mb=1000 - first_room, **extra_readings)
                if on_backoff:
                    on_backoff()

            def poll(delay):
                time.time.return_value += delay
                readings_box.update(unit_memory_current_mb=400, building_cpu_used=None,
                                    building_cpu_waited=None)

            gate.time.sleep = poll
            with patch.object(turns, "time", Clock(backoff)):
                turns.transient_wait(out, 60)
            self.assertEqual(gate.slot_place(record.read_state(trial)), "holding")

        # 200 MiB room: live (500) and startup (281.25) both hold; learned growth (171.875) admits.
        run_backoff(200)
        held, grant = rows()[-2:]
        for row, admitted in ((held, 0), (grant, 1)):
            self.assertEqual((row["admitted"], row["trial_admitted"], row["peak_mb"],
                              row["trial_peak_mb"], row["startup_mb"], json.loads(row["starters"])),
                             (admitted, 1, 500, 171.875, None,
                              {"incoming": {"kind": "growth", "growth_mb": 171.875}, "starters": []}))

        # CPU starvation and zero learned growth preserve non-memory gates and zero growth pricing.
        run_backoff(600, building_cpu_used=1, building_cpu_waited=2)
        self.assertEqual((rows()[-2]["admitted"], rows()[-2]["trial_admitted"],
                          rows()[-2]["trial_peak_mb"]), (0, 0, 171.875))
        with patch.object(memory_forecast, "forecast", return_value=(281.25, 0.0)):
            run_backoff(0)
        zero_held, zero_grant = rows()[-2:]
        self.assertEqual((zero_held["admitted"], zero_held["trial_admitted"],
                          zero_held["trial_peak_mb"], zero_held["startup_mb"],
                          json.loads(zero_grant["starters"])),
                         (0, 1, 0.0, None, {"incoming": {"kind": "growth", "growth_mb": 0.0}, "starters": []}))

        # Without growth history, a continuing retry retains live 500 (not startup 281.25).
        sql("DELETE FROM launch_memory WHERE first=0")
        run_backoff(400)
        fb_held, fb_grant = rows()[-2:]
        for row, admitted in ((fb_held, 0), (fb_grant, 1)):
            self.assertEqual((row["admitted"], row["trial_admitted"], row["peak_mb"],
                              row["trial_peak_mb"], row["startup_mb"], json.loads(row["starters"])),
                             (admitted, admitted, 500, 500, None,
                              {"incoming": {"kind": "growth", "growth_mb": None}, "starters": []}))

        # Retries are never scored as startup or startup fallback even with a first=1 row at that slot.
        sql("INSERT OR REPLACE INTO runs (run_id, started_at, final_state, finished_at) "
            "VALUES ('trial', ?, 'pass', ?)", (now, time.time() + 10))
        for slot in (grant["slot_started_at"], fb_grant["slot_started_at"]):
            sql("INSERT INTO launch_memory VALUES ('trial', ?, ?, ?, 1, 'reviewer', 1, 100, 400)",
                (boot, slot, int((slot + 1) * 10**9)))
        for poll in memory_comparison.evaluate(now)[1:]:
            self.assertIsNone(poll["startup"])
            self.assertEqual(poll["starters"], [])

        # Replaced scope (new inode) during backoff starts over as startup despite prior slot_started_at.
        seed_growth()
        run_backoff(400, on_backoff=lambda: (
            scope.rename(scope.with_name(f"gone-{scope.stat().st_ino}")),
            mount_scope("agentkit-run-trial.scope")))
        for row, admitted in zip(rows()[-2:], (0, 1)):
            self.assertEqual((row["admitted"], row["trial_admitted"], row["trial_peak_mb"],
                              row["startup_mb"], json.loads(row["starters"])), (admitted, 1, 281.25, 281.25, []))

        # Pre-grant snapshot with a new owner, boot, birth, scope or run uses startup; matching uses growth.
        launch_memory.launch(trial, "reviewer")
        base = dict(record.read_state(trial), state="queued", slot_waiting=True, queued_at=time.time())
        record.save_state(trial, {**base, "state": "pass"})
        with gate.admission():
            self.assertTrue(gate.claim_slot(dict(base), dict(readings_box)))
        self.assertEqual((rows()[-1]["trial_peak_mb"], rows()[-1]["startup_mb"]), (171.875, None))
        for change in ({"pid": pid + 1}, {"process_identity": {"boot": boot, "ticks": ticks + 1}},
                       {"process_identity": {"boot": "other-boot", "ticks": ticks}},
                       {"scope": "agentkit-run-trial-2"}, {"run_id": "other"}):
            with self.subTest(change=change), gate.admission():
                self.assertTrue(gate.claim_slot({**base, **change}, dict(readings_box)))
            row = rows()[-1]
            self.assertEqual((row["admitted"], row["trial_peak_mb"], row["startup_mb"],
                              json.loads(row["starters"])), (1, 281.25, 281.25, []))


if __name__ == "__main__":
    unittest.main()
