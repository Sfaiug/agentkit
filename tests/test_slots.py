"""Host resource admission is conservative, FIFO, and counts what runs let in may still take;
with nothing measured, a run waits a poll behind the last let in."""

import json
import os
import resource
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, gc, handback, history, host, machine_setup, retry_slot, run  # noqa: E402
from agentkit import gitcall, menu, pair_clock, record, status, statusbar, watch


HEALTHY = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
           "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}


class Slots(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"AK_MAX_RUNS": "1", "AK_MIN_FREE_MB": "3072",
                                           "AK_MAX_LOAD": "8"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.owner = patch.object(record, "process_owner", return_value={"pid": 1})
        self.owner.start()
        self.addCleanup(self.owner.stop)
        # claim_slot leaves the queue it decided beside the runs
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-slots-", dir=REPO)
        self.addCleanup(temp.cleanup)
        runs = patch.object(config, "RUNS", Path(temp.name))
        runs.start()
        self.addCleanup(runs.stop)
        home = patch.object(config, "HOME", Path(temp.name))
        home.start()
        self.addCleanup(home.stop)

    def claim(self, readings, state=None):
        state = {"run_id": "r", "run_depth": 0, **(state or {})}
        with patch.object(host, "host_readings", return_value=readings):
            return gate.claim_slot(state), state

    def test_memory_low_waits_then_admits_once_healthy(self):
        state = {"run_id": "r", "run_depth": 0}
        low = {**HEALTHY, "free_mb": 1024}
        with patch.object(host, "host_readings", side_effect=[low, HEALTHY]):
            self.assertFalse(gate.claim_slot(state))
            self.assertEqual(state["slot_wait_reason"], "waiting for memory · 1 G free, needs 3 G")
            self.assertTrue(gate.claim_slot(state))
        self.assertEqual(state["state"], "running")

    def test_high_load_explains_wait(self):
        admitted, state = self.claim({**HEALTHY, "load": 41})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"], "waiting for the host to calm · load 41, limit 8")

    def test_unit_memory_ceiling_explains_wait(self):
        admitted, state = self.claim({**HEALTHY, "unit_memory_current_mb": 901,
                                      "unit_memory_high_mb": 1000})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"],
                         "waiting for the unit's memory · 0.9 of 1 G")

    def test_depth_one_is_never_host_gated(self):
        state = {"run_id": "worker", "run_depth": 1}
        with patch.object(host, "host_readings", side_effect=AssertionError("must not read")):
            self.assertTrue(gate.claim_slot(state))

    def test_a_missed_identity_lookup_keeps_the_birth_its_receipt_holds_for_this_pid(self):
        birth = {"boot": "acme-boot", "ticks": 1}
        for depth in (0, 1):
            for pid, kept in ((1, birth), (2, None)):
                state = {"run_id": "r", "run_depth": depth, "pid": pid, "process_identity": birth}
                with self.subTest(depth=depth, pid=pid), \
                        patch.object(record, "process_owner",
                                     return_value={"pid": 1, "process_identity": None}), \
                        patch.object(gate, "_host_admits", return_value=True):
                    self.assertTrue(gate.claim_slot(state))
                self.assertEqual((state["pid"], state["process_identity"]), (1, kept))

    def test_fifo_waiter_cannot_overtake(self):
        state = {"run_id": "behind", "run_depth": 0}
        with patch.object(gate, "_slot_census", return_value=([], 1, [], {})), \
                patch.object(host, "host_readings", side_effect=AssertionError("must not read")):
            self.assertFalse(gate.claim_slot(state))
        self.assertEqual(state["slot_wait_kind"], "count")

    def test_zero_max_runs_disables_all_gates(self):
        state = {"run_id": "r", "run_depth": 0}
        with patch.dict(os.environ, {"AK_MAX_RUNS": "0"}), \
                patch.object(host, "host_readings", side_effect=AssertionError("must not read")):
            self.assertTrue(gate.claim_slot(state))

    def test_zero_minimum_disables_memory_gate(self):
        state = {"run_id": "r", "run_depth": 0}
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0", "AK_MAX_LOAD": "8"}), \
                patch.object(host, "host_readings", return_value={**HEALTHY, "free_mb": 0}):
            self.assertTrue(gate.claim_slot(state))

    def test_zero_maximum_disables_load_gate(self):
        state = {"run_id": "r", "run_depth": 0}
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "3072", "AK_MAX_LOAD": "0"}), \
                patch.object(host, "host_readings", return_value={**HEALTHY, "load": 400}):
            self.assertTrue(gate.claim_slot(state))

    def test_unknown_readings_fail_open(self):
        state = {"run_id": "r", "run_depth": 0}
        with patch.object(host, "host_readings", return_value={}):
            self.assertTrue(gate.claim_slot(state))
        self.assertEqual(state["state"], "running")

    def test_a_run_let_in_holds_the_next_a_poll_naming_steadiness(self):
        state = {"run_id": "r", "run_depth": 0}
        with patch.object(host, "host_readings", return_value=HEALTHY):
            self.assertTrue(gate.claim_slot({"run_id": "other", "run_depth": 0}))
            self.assertFalse(gate.claim_slot(state))
            self.assertEqual(state["slot_wait_reason"],
                             "waiting for steady readings · 4 G free, load 1")
            self.assertNotIn("slot_wait_kind", state)
            later = time.time() + gate.SLOT_POLL
            with patch.object(gate, "time", Mock(time=lambda: later)):
                self.assertTrue(gate.claim_slot(state))
        self.assertEqual(state["state"], "running")

    def test_what_runs_let_in_may_still_take_holds_in_place_of_a_poll_and_says_so(self):
        roomy = {**HEALTHY, "free_mb": 8192, "unit_memory_high_mb": 16384}
        with patch.object(history, "recent_peak_rss_mb", return_value=2048), \
                patch.object(history, "peaks_so_far", return_value={"other": 512}), \
                patch.object(gate, "_slot_census", return_value=([], 0, [], {})) as census, \
                patch.object(host, "frozen_cgroup", return_value=None):
            self.assertTrue(self.claim(roomy, {"run_id": "other"})[0])
            census.return_value = ([{"run_id": "other"}], 0, [], {})
            self.assertTrue(self.claim(roomy)[0])
            for readings, reason, kind in (
                    ({**roomy, "free_mb": 4096}, "waiting for memory · 4 G free, 1 starting run "
                     "may take 1.5 G more, needs 3 G", "memory"),
                    ({**roomy, "unit_memory_high_mb": 3000}, "waiting for the unit's memory · "
                     "2.8 G left, 1 starting run may take 1.5 G more, a run needs 2 G",
                     "unit memory")):
                admitted, state = self.claim(readings)
                self.assertFalse(admitted)
                self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                                 (reason, kind))

    def test_admission_clears_wait_reason(self):
        state = {"run_id": "r", "run_depth": 0}
        low = {**HEALTHY, "free_mb": 1024}
        with patch.object(host, "host_readings", side_effect=[low, HEALTHY]):
            self.assertFalse(gate.claim_slot(state))
            self.assertEqual(state["slot_wait_kind"], "memory")
            self.assertTrue(gate.claim_slot(state))
        self.assertNotIn("slot_wait_reason", state)
        self.assertNotIn("slot_wait_kind", state)

    def test_disabled_gates_render_as_off(self):
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0", "AK_MAX_LOAD": "0"}), \
                patch.object(host, "host_readings", return_value=HEALTHY), \
                patch.object(gate, "_heavy_held", return_value=[]), \
                patch.object(config, "max_gates", return_value=None):
            self.assertEqual(gate.host_status_line(),
                             "host: 8 cpus · load 1 · 4 G free · "
                             "a run is admitted (host memory and load gates off)\n"
                             "heavy suites: 2 at once (derived)")
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "3072", "AK_MAX_LOAD": "0"}), \
                patch.object(host, "host_readings", return_value=HEALTHY), \
                patch.object(gate, "_heavy_held", return_value=[]), \
                patch.object(config, "max_gates", return_value=None):
            self.assertEqual(gate.host_status_line(),
                             "host: 8 cpus · load 1 · 4 G free · "
                             "a run is admitted while ≥ 3 G free\n"
                             "heavy suites: 2 at once (derived)")

    def test_a_launch_lets_no_run_in(self):
        with tempfile.TemporaryDirectory(prefix=".ak-test-slots-", dir=REPO) as temp:
            runs = Path(temp) / "runs"
            runs.mkdir()
            with patch.object(config, "RUNS", runs), \
                    patch.object(host, "host_readings", return_value=HEALTHY), \
                    patch.object(run, "history_start"), \
                    patch.object(run, "redress_seat"), patch.object(handback, "redress_seat"), \
                    patch.dict(os.environ, {"AGENTKIT_SESSION": "",
                                            "AK_RUN_DEPTH": "0"}):
                directory = runs / "r"
                directory.mkdir()
                run.capture_launch(directory)
                state = record.read_state(directory)
                # the process that waits owns the start
                self.assertEqual(state["state"], "queued")

    def admitted(self):
        self.enterContext(patch.object(gate, "claim_slot", side_effect=AssertionError("already granted")))
        directory = config.RUNS / "admitted"
        directory.mkdir()
        state = dict(run_id=directory.name, state="running", pid=os.getpid(), slot_waiting=False)
        record.save_state(directory, state)
        return directory, state

    def test_pinned_return_reads_only_its_own_receipt(self):
        directory, state = self.admitted()
        with patch.object(record, "prewarm_unended", wraps=record.prewarm_unended) as scans:
            self.assertEqual(gate.wait_for_slot(directory), state)
        scans.assert_not_called()

    def test_retry_must_validate_even_with_a_matching_pid(self):
        directory, state = self.admitted()
        validate = Mock(side_effect=config.Error("replaced"))
        with self.assertRaisesRegex(config.Error, "replaced"):
            gate.wait_for_slot(directory, validate=validate)
        validate.assert_called_once_with(state)

    def test_pinned_return_rechecks_ownership_under_lock(self):
        directory, state = self.admitted()
        lock = gate.slot_lock

        def changed(run_dir=None):
            record.save_state(directory, {**state, "pid": os.getpid() + 1})
            return lock(run_dir)

        with patch.object(gate, "slot_lock", changed), \
                patch.object(record, "process_active", return_value=True):
            with self.assertRaisesRegex(record.StopRequested, "another process"):
                gate.wait_for_slot(directory)

    def test_failed_announcement_lookup_does_not_stop_admission(self):
        for error in (record.StopRequested, gitcall.Stopped, OSError):
            directory, _ = self._put_queued("acme", 10000, pid=os.getpid())
            (directory / "log.txt").touch()
            with patch.object(time, "time", return_value=10001), patch.object(gate, "_sleep_poll"), \
                    patch.object(gate, "slot_note", side_effect=error), \
                    patch.object(gc, "disk_short", side_effect=[(2048, 5120), None]), \
                    patch.object(host, "host_readings", return_value=HEALTHY):
                if error is OSError:
                    self.assertEqual(gate.wait_for_slot(directory)["state"], "running")
                else:
                    with self.assertRaises(error):
                        gate.wait_for_slot(directory)

    def test_wait_receipt_needs_only_one_free_descriptor(self):
        log = config.RUNS / "log.txt"
        with log.open("w") as preflight:
            preflight.write("preflight complete\n")
            # Closing the lowest available descriptor leaves exactly one below this limit.
            limit = preflight.fileno() + 1
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (limit, limits[1]))
        try:
            gate._prepend_wait_receipt(log, "waited · acme\n")
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, limits)
        self.assertEqual(log.read_text(), "waited · acme\npreflight complete\n")

    def test_wait_log_names_memory_reason_and_keeps_a_concurrent_freeze(self):
        with tempfile.TemporaryDirectory(prefix=".ak-test-slots-", dir=REPO) as temp:
            root = Path(temp)
            runs = root / "runs"
            runs.mkdir()
            with patch.object(config, "RUNS", runs), patch.object(config, "HOME", root), \
                    patch.object(gate, "SLOT_POLL", .001), \
                    patch.object(host, "host_readings",
                                 side_effect=[{**HEALTHY, "free_mb": 1024}, HEALTHY, HEALTHY]), \
                    patch.object(run, "redress_seat"), patch.object(handback, "redress_seat"):
                directory = runs / "r"
                directory.mkdir()
                log = directory / "log.txt"
                log.write_text("started · acme\n")
                opening = Path.open

                def open_log(path, mode="r", *args, **kwargs):
                    stream = opening(path, mode, *args, **kwargs)
                    if path == log and "+" in mode:
                        read = stream.read

                        def snapshot(*args):
                            content = read(*args)
                            watch.note_freeze(directory, "acme.scope", time.time())
                            return content

                        stream.read = snapshot
                    return stream

                history.start_run("r", repo="/home/fixture/code/acme")
                record.save_state(directory, {"run_id": "r", "state": "queued",
                                            "slot_waiting": True, "queued_at": time.time(),
                                            "pid": os.getpid(), "run_depth": 0})
                with patch.object(Path, "open", open_log):
                    gate.wait_for_slot(directory)
                receipt, started, freeze = log.read_text().splitlines()
                self.assertRegex(receipt, r"^waited \d+ min for a slot \(memory\)$")
                self.assertEqual(started, "started · acme")
                self.assertRegex(freeze, r"^\[([\d:]+)\] host frozen since \1; stall clock paused$")
                # the history row keeps the wait its waiter counted
                self.assertGreater(history.get("r")["slot_wait_seconds"], 0)

    def _put_queued(self, run_id, queued_at, **extra):
        directory = config.RUNS / run_id
        directory.mkdir(exist_ok=True)
        state = {"run_id": run_id, "state": "queued", "slot_waiting": True,
                 "queued_at": queued_at, "run_depth": 0, **extra}
        record.save_state(directory, state)
        return directory, state

    def _refused(self, state, since, readings=None):
        at = time.time()
        self.assertFalse(gate.claim_slot(state, readings=readings))
        self.assertEqual((state["slot_wait_since"], state["slot_wait_at"]), (since, at))

    def _seat_wait(self, now):
        self.enterContext(patch.object(config, "STATE", config.HOME / "state"))
        config.STATE.mkdir()
        self.enterContext(patch.object(config, "TMP", config.HOME))
        self.enterContext(patch.object(config, "ensure_dirs"))
        self.enterContext(patch.object(gc, "disk_short", return_value=(2048, 5120)))
        clock = self.enterContext(patch.object(time, "time", return_value=now))
        config.save_session(config.load(), "fix-api", "fable", ["opus"])
        return clock

    def _play(self, clock, at):
        clock.return_value = at
        config.set_seat_paused("fix-api", True)
        config.set_seat_paused("fix-api", False)

    def _display(self, state, reason, since, note):
        task = menu.task_projection(state)
        self.assertEqual((task.reason, task.since), (reason, since))
        self.assertEqual(gate.slot_note(state), note)
        self.assertEqual(status._activity(config.RUNS / "acme", state),
                         ("waiting", note + (" · " + task.age if since else "")))

    def test_only_the_waiter_can_confirm_a_refusal_after_play(self):
        clock = self._seat_wait(10000)
        slot = "waiting for a slot"
        for ahead in (0, 1):
            if ahead:
                _, leader = self._put_queued("first", 9000, first=True)
            directory, state = self._put_queued("acme", 9800, launched_session="fix-api")
            clock.return_value = 10000
            self._refused(state, since=10000)
            record.save_state(directory, state)
            self._play(clock, 10100)
            clock.return_value = 10050
            if ahead:
                self.assertFalse(gate.claim_slot(leader))
            self._display(state, slot, None, gate.slot_line(ahead))
            with patch.object(gc, "disk_short", return_value=None):
                self._refused(state, since=10050, readings=dict(HEALTHY, free_mb=1024))
            clock.return_value = 10120
            self._display(state, slot if ahead else "waiting for memory", 10050, state["slot_wait_reason"])
            self._play(clock, 10100)  # Same wall date, different Play.
            self._display(state, slot, None, gate.slot_line(ahead))

    def test_older_waiters_refusal_after_play_survives_a_peer_poll(self):
        clock = self._seat_wait(9600)
        directory, state = self._put_queued("acme", 9500, launched_session="fix-api")
        self._refused(state, since=9600)
        self._play(clock, 9620)
        clock.return_value = 9630
        gate._save_queue(0, ["acme"], poller="acme")
        path = config.RUNS / ".slots.queue"
        snapshot = json.loads(path.read_text())
        snapshot.pop("poller")
        path.write_text(json.dumps(snapshot))
        disk = dict(state, slot_wait_at=9630, slot_wait_reason="waiting for disk · 1 G free, needs 5 G")
        memory = dict(disk, slot_wait_since=9630, slot_wait_kind="memory",
                      slot_wait_reason="waiting for memory · 1 G free, needs 3 G")
        clock.return_value = 9700

        def renewed():
            self._display(disk, "waiting for disk", None, disk["slot_wait_reason"])
            self._display(memory, "waiting for memory", 9630, memory["slot_wait_reason"])

        renewed()
        record.save_state(directory, disk)
        _, peer = self._put_queued("later", 9680)
        self.assertFalse(gate.claim_slot(peer))
        renewed()
        gate._save_queue(0, ["later", "acme"], poller="later")
        gate._save_queue(0, ["acme", "later"], poller="later")
        for receipt in (disk, memory):
            self._display(receipt, "waiting for a slot", None, gate.slot_line(0))

    def test_older_waiters_new_cause_needs_no_play_or_matching_process(self):
        clock = self._seat_wait(9600)
        note = "waiting for memory · 1 G free, needs 3 G"
        for seat, first, handoff in ((None, False, False), ("fix-api", True, False),
                                     ("fix-api", False, False), ("fix-api", False, True)):
            with self.subTest(seat=seat, first=first, handoff=handoff):
                clock.return_value = 9600
                _, state = self._put_queued("acme", 9500, launched_session=seat, first=first, pid=100)
                self.assertFalse(gate.claim_slot(state, launch=handoff))
                if handoff:
                    state.update(pid=200, process_identity="worker-200")
                    self._play(clock, 9620)
                clock.return_value = 9630
                gate._save_queue(0, ["acme"], poller="acme")
                state.update(slot_wait_since=9630, slot_wait_at=9630,
                             slot_wait_kind="memory", slot_wait_reason=note)
                clock.return_value = 9700
                self._display(state, "waiting for memory", 9630, note)

    def test_clock_catch_up_cannot_confirm_an_older_refusal_beyond_the_snapshot(self):
        clock = self._seat_wait(9600)
        directory, state = self._put_queued("acme", 9500, launched_session="fix-api")
        self._refused(state, since=9600)
        clock.return_value = 9650
        gate._save_queue(0, ["acme"], poller="acme")
        state["slot_wait_at"] = 9650
        record.save_state(directory, state)
        self._display(state, "waiting for disk", 9600, state["slot_wait_reason"])
        self._play(clock, 9630)
        clock.return_value = 9640
        _, peer = self._put_queued("later", 9680)
        self.assertFalse(gate.claim_slot(peer))
        memory = dict(state, slot_wait_since=9650, slot_wait_kind="memory",
                      slot_wait_reason="waiting for memory · 1 G free, needs 3 G")
        for clock.return_value in (9640, 9670):
            for receipt in (state, memory):
                self._display(receipt, "waiting for a slot", None, gate.slot_line(0))

    def test_older_sample_keeps_a_play_already_seen_by_the_waiter(self):
        clock = self._seat_wait(9600)
        _, state = self._put_queued("acme", 9500, launched_session="fix-api", slot_wait_kind="disk",
                                    slot_wait_reason="waiting for disk · 2 G free, needs 5 G")
        self._play(clock, 9680)
        clock.return_value = 9600
        self._refused(state, since=9600)
        clock.return_value = 9650
        gate._save_queue(0, ["acme"], poller="acme", refusal=state)
        state.pop("slot_wait_head")
        state["slot_wait_at"] = 9650
        self._display(state, "waiting for disk", 9600, state["slot_wait_reason"])
        self._play(clock, 9590)
        clock.return_value = 9700
        self._display(state, "waiting for a slot", None, gate.slot_line(0))
        self._play(clock, 9710)
        clock.return_value = 9720
        gate._save_queue(0, ["acme"], poller="acme")
        note = "waiting for memory · 1 G free, needs 3 G"
        state.update(slot_wait_since=9720, slot_wait_at=9720, slot_wait_kind="memory", slot_wait_reason=note)
        self._display(state, "waiting for memory", 9720, note)

    def test_each_play_at_the_same_wall_time_restarts_the_wait_once(self):
        clock = self._seat_wait(10000)
        for kind in ("disk", "count"):
            if kind == "count":
                self._put_queued("first", 9000, first=True)
            directory, state = self._put_queued("acme", 9800, launched_session="fix-api")
            clock.return_value = 10000
            self._refused(state, since=10000)
            for start in (10100, 10200, 10300):
                self._play(clock, 10040)
                clock.return_value = start - 10
                with patch.object(config, "followed_session", side_effect=OSError):
                    self._refused(state, since=state["slot_wait_since"])
                for clock.return_value in (start, start + 40):
                    self._refused(state, since=start)
                    self.assertEqual(state["slot_wait_kind"], kind)
                    record.save_state(directory, state)
                    state = record.read_state(directory)

    def test_clock_recovery_during_a_seat_outage_cannot_cover_an_unseen_play(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api")
        with patch.dict(os.environ, {pair_clock.NOW: "bad"}):
            self._refused(state, since=10000)
        self._play(clock, 10020)
        for reader in ("followed_session", "seat_paused_at"):
            clock.return_value += 5
            with patch.object(config, reader, side_effect=OSError):
                self._refused(state, since=10000)
        for clock.return_value in (10040, 10050):
            self._refused(state, since=10040)

    def test_exemption_without_a_clock_keeps_the_latest_known_observation(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
        self._refused(state, since=10000)
        clock.return_value = 10020
        config.set_seat_paused("fix-api", True)
        self._refused(state, since=10000)
        clock.return_value = 10030
        with patch.dict(os.environ, {pair_clock.NOW: "bad"}):
            self._refused(state, since=10000)
        state.pop("first")
        clock.return_value = 10020
        config.set_seat_paused("fix-api", False)
        clock.return_value = 10040
        self._refused(state, since=10040)

    def test_priority_covers_only_plays_through_its_last_exempt_poll(self):
        clock = self._seat_wait(10000)
        for kind in ("disk", "count"):
            if kind == "count":
                self._put_queued("first", 9000, first=True)
            _, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
            clock.return_value = 10000
            self._refused(state, since=10000)
            self._play(clock, 10040)
            clock.return_value = 10050
            with patch.object(config, "followed_session", side_effect=OSError):
                self._refused(state, since=10000)
            state.pop("first")
            clock.return_value = 10060
            self._refused(state, since=10000)
            state["first"] = True
            config.set_seat_paused("fix-api", True)
            clock.return_value = 10090
            with patch.object(config, "seat_paused_at", side_effect=AttributeError):
                self._refused(state, since=10000)
            state.pop("first")
            clock.return_value = 10100
            with patch.object(config, "followed_session", side_effect=OSError):
                self._refused(state, since=10000)
            clock.return_value = 10070
            config.set_seat_paused("fix-api", False)
            for clock.return_value in (10130, 10160):
                self._refused(state, since=10130)
                self.assertEqual(state["slot_wait_kind"], kind)

    def test_count_crossing_its_queue_date_corrects_only_without_a_resume(self):
        clock = self._seat_wait(10000)
        self._put_queued("first", 9000, first=True)
        self._play(clock, 9950)
        _, state = self._put_queued("acme", 10000, launched_session="fix-api")
        for clock.return_value, since in ((9800, 9800), (9850, 9800), (10020, 10020)):
            self._refused(state, since=since)
        self._play(clock, 9950)
        for clock.return_value in (9700, 9900, 10030):
            self._refused(state, since=9700)
            self._display(state, "waiting for a slot", 9700, gate.slot_line(1))
        config.set_seat_paused("fix-api", True)
        self._refused(state, since=10030)
        config.set_seat_paused("fix-api", False)
        clock.return_value = 9800
        with patch.object(config, "followed_session", side_effect=OSError):
            self._refused(state, since=9800)
        for clock.return_value in (9900, 10100):
            self._refused(state, since=9800)
            self.assertEqual(state["slot_wait_kind"], "count")

    def test_change_of_cause_during_an_outage_covers_play_before_that_change(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api")
        self._refused(state, since=10000)
        self._play(clock, 10200)
        clock.return_value = 10020
        self._put_queued("first", 9000)
        with patch.object(config, "followed_session", side_effect=OSError):
            self._refused(state, since=10020)
        self.assertIsNone(state["slot_wait_play"]["edge"])
        clock.return_value = 10210
        self._refused(state, since=10020)
        # A new cause also starts with its own wall evidence when the stamp reader fails.
        self._play(clock, 10220)
        record.save_state(config.RUNS / "first", dict(run_id="first", state="pass", slot_waiting=False))
        clock.return_value = 10230
        with patch.object(config, "followed_session", side_effect=OSError):
            self._refused(state, since=10230)
        clock.return_value = 10240
        with patch.object(config, "seat_played", side_effect=AttributeError):
            self._refused(state, since=10230)

    def test_play_falls_back_to_the_edge_only_when_the_stamps_cannot_be_compared(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api")
        with patch.dict(os.environ, {pair_clock.NOW: "9900 50 old"}):
            self._play(clock, 9900)
            clock.return_value = 10000
            self._refused(state, since=10000)
        with patch.dict(os.environ, {pair_clock.NOW: "9900 500 new"}):
            self._play(clock, 9900)
            clock.return_value = 10020
            self._refused(state, since=10000)  # 500 on another boot cannot order the two Plays.
        with patch.dict(os.environ, {pair_clock.NOW: "9900 501 new"}):
            self._play(clock, 9900)
            clock.return_value = 10025
            self._refused(state, since=10025)
        with patch.dict(os.environ, {pair_clock.NOW: "bad"}):
            self._play(clock, 9950)
            clock.return_value = 10030
            self._refused(state, since=10030)
            clock.return_value = 10035
            with patch.object(config, "followed_session", return_value=("fix-api", {})):
                self._refused(state, since=10030)
            clock.return_value = 10040
            self._refused(state, since=10030)
        with patch.object(config, "seat_played", side_effect=AttributeError):
            self._refused(state, since=10030)

    def _assert_play(self, state, **expected):
        play = state["slot_wait_play"]
        self.assertEqual({key: play[key] for key in expected}, expected)

    def test_priority_seen_only_by_a_peer_cannot_cover_play_during_an_old_wait(self):
        clock = self._seat_wait(10000)
        _, peer = self._put_queued("later", 9900)
        for kind in ("disk", "count"):
            if kind == "count":
                self._put_queued("urgent", 9000, first=True)
            directory, state = self._put_queued("acme", 9800, launched_session="fix-api")
            clock.return_value = 10000
            self._refused(state, since=10000)
            self._play(clock, 10020)
            clock.return_value = 10070
            gate.slot_counts(state, remember=True)
            state["slot_wait_at"] = 10070  # An older worker left the original Play receipt.
            record.save_state(directory, dict(state, first=True))
            clock.return_value = 10050  # Only the peer sees priority, after a clock correction.
            self.assertFalse(gate.claim_slot(peer))
            for clock.return_value in (10100, 10150):
                self._refused(state, since=10100)
                self.assertEqual(state["slot_wait_kind"], kind)

    def test_old_priority_poll_covers_play_through_loss_of_priority_and_a_seat_outage(self):
        clock = self._seat_wait(10000)
        for kind in ("disk", "count"):
            if kind == "count":
                self._put_queued("urgent", 9000, first=True)
            _, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
            clock.return_value = 10000
            self._refused(state, since=10000)
            self._play(clock, 10040)
            clock.return_value = 10060
            self._refused(state, since=10000)
            state["slot_wait_at"] = 10061  # The host check finished after the queue write.
            state.pop("slot_wait_play")
            state.pop("first")
            clock.return_value = 10100
            with patch.object(config, "followed_session", side_effect=OSError):
                self._refused(state, since=10000)
            clock.return_value = 10150
            self._refused(state, since=10000)
            self.assertEqual(state["slot_wait_kind"], kind)
            self._play(clock, 10160)
            clock.return_value = 10170
            self._refused(state, since=10170)

    def test_queue_without_a_poller_only_covers_plays_through_its_priority_sample(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
        self._refused(state, since=10000)
        clock.return_value = 10040
        gate.slot_counts(state, remember=True)
        path = config.RUNS / ".slots.queue"
        snapshot = json.loads(path.read_text())
        snapshot.pop("poller")
        state["slot_wait_at"] = 10060
        state.pop("first")
        for play, since in ((10020, 10000), (10050, 10100)):
            path.write_text(json.dumps(snapshot))
            self._play(clock, play)
            clock.return_value = 10100
            self._refused(state.copy(), since=since)

    def test_refusal_keeps_the_observed_play_through_failed_reads_and_loss_of_priority(self):
        clock = self._seat_wait(10000)
        for kind in ("disk", "count"):
            if kind == "count":
                self._put_queued("first", 9000, first=True)
            directory, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
            clock.return_value = 10000
            self._refused(state, since=10000)
            for clock.return_value, paused in ((10020, True), (10050, False)):
                config.set_seat_paused("fix-api", paused)
                self._refused(state, since=10000)
                self.assertEqual(state["slot_wait_kind"], kind)
                self.assertEqual(state["slot_wait_play"]["edge"], clock.return_value)
                self.assertIs(state["slot_wait_play"]["paused"], paused)
            for priority in (True, False):
                if not priority:
                    state.pop("first")
                for reader, error in (("followed_session", OSError), ("seat_paused_at", AttributeError)):
                    record.save_state(directory, state)
                    state = record.read_state(directory)
                    clock.return_value += 10
                    with patch.object(config, reader, side_effect=error):
                        self._refused(state, since=10000)
                    self._assert_play(
                        state,
                        edge=10050, paused=None if reader == "followed_session" else False,
                        priority=priority, priority_at=clock.return_value if priority else 10070,
                        since=10000, at=clock.return_value, queued=9800, head=state.get("slot_wait_head"))

    def test_play_evidence_belongs_only_to_the_matching_refusal(self):
        clock = self._seat_wait(10000)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api", first=True)
        self._refused(state, since=10000)
        self.assertEqual(state["slot_wait_play"]["edge"], 0)
        state.pop("first")
        clock.return_value = 10050
        with patch.object(config, "seat_paused_at", side_effect=AttributeError):
            for stale in (dict(state, slot_wait_at=10020),
                          dict(state, pid=42),
                          dict(state, launched_session="other"),
                          dict(state, queued_at=9700, slot_wait_turn=[9700, 10000]),
                          dict(state, slot_wait_play=dict(state["slot_wait_play"], since=9900)),
                          dict(state, slot_wait_play=dict(state["slot_wait_play"], head="b"))):
                self._refused(stale, since=10000)
                self.assertIsNone(stale["slot_wait_play"]["edge"])
                self.assertIsNone(stale["slot_wait_play"]["priority_at"])
        for reader in ("followed_session", "seat_paused_at", "seat_played"):
            for stop in (record.StopRequested, gitcall.Stopped):
                with patch.object(config, reader, side_effect=stop), self.assertRaises(stop):
                    gate.claim_slot(state)
        with patch.object(gc, "disk_short", return_value=None):
            self.assertTrue(gate.claim_slot(state, readings=HEALTHY))
        self.assertNotIn("slot_wait_play", state)

    def _paused_install(self):
        config.set_seat_paused("fix-api", True)
        _, state = self._put_queued("acme", 9800, launched_session="fix-api", started_at=9800,
                                    review_pr="https://github.com/acme/widget/pull/1")
        mark = config.TMP / gate.update.PUT_BACK / "handed"
        mark.parent.mkdir()
        return state, mark

    def test_refusal_uses_the_held_install_exemption_even_if_it_expires_before_ranking(self):
        clock = self._seat_wait(10000)
        state, mark = self._paused_install()
        mark.write_text(json.dumps(dict(seat="fix-api", at=9700, told=True)))

        def expire(*args):
            mark.unlink()
            return 0, "acme/widget"

        clock.return_value = 10010
        with patch.object(gate.update, "_git", side_effect=expire) as git, \
                patch.object(gate.update, "first_place", wraps=gate.update.first_place) as first, \
                patch.object(config, "followed_session", wraps=config.followed_session) as follow, \
                patch.object(config, "seat_paused_at", wraps=config.seat_paused_at) as edge:
            self._refused(state, since=10010)
            git.assert_called_once()
            self.assertEqual(first.call_count, 3)  # pause, rank, host
            self.assertEqual(follow.call_count, 2)  # resolve and confirm
            edge.assert_called_once()
        self.assertEqual(state["slot_wait_kind"], "disk")
        self.assertIs(state["slot_wait_play"]["priority"], True)
        self.assertEqual(state["slot_wait_play"]["priority_at"], 10010)
        self._display(state, "waiting for disk", 10010, state["slot_wait_reason"])
        clock.return_value = 10020
        self._refused(state, since=10020)
        self.assertEqual(state["slot_wait_kind"], "paused")
        self.assertNotIn("slot_wait_play", state)
        state["slot_started_at"] = 9900
        with patch.object(config, "seat_paused_at") as edge:
            self._refused(state, since=10020)
            edge.assert_not_called()
        self.assertEqual(state["slot_wait_kind"], "disk")
        self.assertNotIn("slot_wait_play", state)
        self._play(clock, 10030)
        clock.return_value = 10040
        with patch.object(config, "seat_played") as played:
            self._refused(state, since=10020)
            played.assert_not_called()

    def test_held_install_covers_play_on_the_first_count_after_a_pause(self):
        clock = self._seat_wait(10000)
        self._put_queued("urgent", 9000, first=True)
        state, mark = self._paused_install()
        self._refused(state, since=10000)
        mark.write_text(json.dumps(dict(seat="fix-api", at=9700, told=True)))
        config.set_seat_paused("fix-api", False)
        clock.return_value = 9900
        with patch.object(gate.update, "_git", return_value=(0, "acme/widget")):
            self._refused(state, since=9900)
        self.assertIs(state["slot_wait_play"]["priority"], True)
        mark.unlink()
        clock.return_value = 10050
        self._refused(state, since=9900)
        self.assertEqual(state["slot_wait_kind"], "count")
        self._play(clock, 10000)
        clock.return_value = 10100
        self._refused(state, since=10100)

    def test_refusal_clock_persists_across_numbers_resets_on_new_cause_and_clears(self):
        state = {"run_id": "acme", "state": "queued", "slot_waiting": True, "queued_at": 9400}
        with patch.object(gc, "disk_short", side_effect=[(4096, 5120), (4000, 5120), None, None, None]), \
                patch.object(time, "time", return_value=10000) as clock:
            self._refused(state, since=10000)
            clock.return_value = 10125
            self._refused(state, since=10000)
            task = menu.task_projection(state)
            self.assertEqual((task.reason, task.age), ("waiting for disk", "2m"))
            self.assertIn("waiting for disk 2m", statusbar.whys({"tasks": [task]})[0])
            self.assertEqual(status._activity("acme", state)[1], state["slot_wait_reason"] + " · 2m")
            clock.return_value = 10205
            self._refused(state, since=10205, readings={**HEALTHY, "free_mb": 1024})
            clock.return_value = 10250
            self._refused(state, since=10205, readings={**HEALTHY, "free_mb": 2048})
            clock.return_value = 10300
            self.assertEqual(status._activity("acme", state)[1], state["slot_wait_reason"] + " · 1m")
            self.assertTrue(gate.claim_slot(state, readings=HEALTHY))
            self.assertFalse({"slot_wait_since", "slot_wait_at"}.intersection(state))
        for override in ({"run_depth": 1}, {"run_depth": 0}):
            ungated = {"run_id": "acme", "slot_wait_since": 10000, "slot_wait_at": 10050, **override}
            with patch.dict(os.environ, {"AK_MAX_RUNS": "0" if not override["run_depth"] else "1"}):
                self.assertTrue(gate.claim_slot(ungated))
            self.assertFalse({"slot_wait_since", "slot_wait_at"}.intersection(ungated))

    def test_refusal_clock_distinguishes_thread_slots_peers_ahead_and_steady_readings(self):
        _, first = self._put_queued("first", 9800)
        _, second = self._put_queued("second", 9850)
        _, state = self._put_queued("acme", 9900)
        holder = {"run_id": "busy", "state": "running", "pid": 1, "run_depth": 0}
        with patch.object(gc, "disk_short", return_value=None), \
                patch.object(time, "time", return_value=10000) as clock:
            self._refused(state, since=10000)
            record.save_state(config.RUNS / "second", {**second, "state": "pass", "slot_waiting": False})
            clock.return_value = 10030
            self._refused(state, since=10000)
            record.save_state(config.RUNS / "first", {**first, "state": "pass", "slot_waiting": False})
            clock.return_value = 10060
            with patch.object(gate, "_slot_census", return_value=([holder], 0, ["acme"], {})):
                self._refused(state, since=10060, readings={**HEALTHY, "task_room": (0, 2, [(10, [0])])})
                self.assertEqual(state["slot_wait_kind"], "count")
                clock.return_value = 10090
                self._refused(state, since=10060, readings={**HEALTHY, "task_room": (1, 2, [(20, [0])])})
                task = menu.task_projection(state)
                self.assertEqual((task.reason, task.since), ("waiting for thread slots", 10060))
            clock.return_value = 10120
            self._refused(state, since=10120, readings={**HEALTHY, "free_mb": 1024})
            gate._save_queue(1, ["acme"], let_in={"run_id": "other"})
            clock.return_value = 10130
            with patch.object(history, "recent_peak_rss_mb", return_value=None):
                self._refused(state, since=10130, readings=HEALTHY)
                self.assertEqual(state["slot_wait_kind"], "memory")
                clock.return_value = 10140
                self._refused(state, since=10130, readings={**HEALTHY, "free_mb": 3800})
                self.assertEqual(state["slot_wait_kind"], "memory")
                task = menu.task_projection(state)
                self.assertEqual((task.reason, task.since), ("waiting for steady readings", 10130))

    def test_disk_wait_survives_a_peer_polling_first_after_a_gap(self):
        directory, state = self._put_queued("acme", 9000)
        _, peer = self._put_queued("later", 9200)
        with patch.object(gc, "disk_short", return_value=(2048, 5120)), \
                patch.object(time, "time", return_value=10000) as clock:
            self._refused(state, since=10000)
            record.save_state(directory, state)
            for clock.return_value in (11000, 11030):
                self._refused(peer, since=11000)
            self.assertEqual(gate.slot_queue()[2:4], (["acme", "later"], 11000))
            self.assertEqual(menu.task_projection(state).since, 10000)
            clock.return_value = 11031
            self._refused(state, since=10000)
            gate._save_queue(0, ["later"])
            with patch.object(time, "time", return_value=9999):
                gate._save_queue(0, ["acme", "later"])
            self._refused(state, since=11031)

    def test_clock_steps_back_during_disk_check_and_a_peer_polls_before_the_receipt(self):
        clock = self._seat_wait(9500)
        directory, state = self._put_queued(
            "acme", 9500, launched_session="fix-api", slot_wait_kind="paused", slot_wait_reason=gate.slot_line(None),
            slot_wait_since=9500, slot_wait_at=9500)
        _, peer = self._put_queued("later", 9515)
        config.set_seat_paused("fix-api", True)
        clock.return_value = 9510
        config.set_seat_paused("fix-api", False)
        clock.return_value = 9520

        def disk():
            clock.return_value = 9200
            self.assertFalse(gate.claim_slot(peer))
            return 0, 5120

        with patch.object(gc, "disk_short", side_effect=disk):
            self.assertFalse(gate.claim_slot(state))
        self._assert_play(state, edge=9510, paused=False, priority=False, priority_at=None,
                          since=9200, at=9200, queued=9500, head=state.get("slot_wait_head"))
        record.save_state(directory, state)
        self.assertEqual(gate.slot_queue()[:4], (9200, 0, ["acme", "later"], 9520))
        self.assertEqual(menu.task_projection(state).since, 9200)
        # A pinned peer can preserve only a boolean veto and the scheduler's new start.
        clock.return_value = 9400
        self.assertFalse(gate.claim_slot(peer))
        self.assertEqual(gate.slot_queue()[3], 9400)
        self.assertIs(gate._queue_snapshot()[2], False)
        task = menu.task_projection(record.read_state(directory))
        self.assertEqual((task.reason, task.since), ("waiting for disk", 9200))
        self.assertIn("waiting for disk 3m", statusbar.whys({"tasks": [task]})[0])
        clock.return_value = 9600
        with patch.object(gc, "disk_short", return_value=(2048, 5120)):
            state = record.read_state(directory)
            self._refused(state, since=9200)
            self.assertEqual(state["queued_at"], 9500)
            self.assertEqual(gate._queue_snapshot()[1], 9200)
            self.assertEqual(gate.slot_queue()[3], 9600)
            self.assertEqual(status._activity(directory, state), ("waiting", state["slot_wait_reason"] + " · 6m"))
            clock.return_value = 9650
            self._refused(state, since=9200)

    def test_clock_step_past_last_sample_keeps_only_the_same_head_and_start(self):
        directory, state = self._put_queued("acme", 9000)
        _, peer = self._put_queued("later", 9150)
        self.enterContext(patch.object(gc, "disk_short", return_value=(0, 5120)))
        clock = self.enterContext(patch.object(time, "time", return_value=9200))
        self._refused(state, since=9200)
        clock.return_value = 9520
        self._refused(state, since=9200)
        record.save_state(directory, state)
        clock.return_value = 9210
        self.assertFalse(gate.claim_slot(peer))
        clock.return_value = 9400
        self.assertTrue(gate.claim_slot(dict(run_id="merge", waiting_on={"land": {}})))
        self.assertEqual(gate.slot_queue()[2:4], (["acme", "later"], 9400))
        state = record.read_state(directory)
        self.assertEqual(menu.task_projection(state).since, 9200)
        for change in (dict(slot_started_at=9300), dict(slot_wait_at=9100), dict(queued_at=9100)):
            self.assertIsNone(menu.task_projection(dict(state, **change)).since)
        self._refused(state, since=9200)
        self.assertEqual(menu.task_projection(state).since, 9200)
        for bad in (True, float("nan"), 9100, 9300, 9450):
            self.assertIsNone(menu.task_projection(dict(state, slot_wait_since=bad)).since)
        with patch.object(time, "time", return_value=9150):
            self.assertIsNone(menu.task_projection(state).since)
            self._refused(state.copy(), since=9150)
        gate._save_queue(0, ["later", "acme"])
        gate._save_queue(0, ["acme", "later"])
        self._refused(state, since=9400)

    def test_interrupted_return_cannot_restore_an_undated_refusal(self):
        self.enterContext(patch.object(time, "time", return_value=10000))
        self.enterContext(patch.object(gc, "disk_short", return_value=(2048, 5120)))
        for restored, fields in ((False, {"slot_wait_kind": "disk"}), (True, {})):
            directory, state = self._put_queued(
                "acme", 9000, slot_wait_reason="waiting for disk · 2 G free, needs 5 G", **fields)
            gate._save_queue(0, ["acme"], poller="acme")
            self.assertEqual(menu.task_projection(state).reason, "waiting for disk")
            gate._save_queue(0, ["urgent", "acme"])
            if restored:
                gate._save_queue(0, ["acme"])
            with patch.object(gate, "_host_admits", side_effect=record.StopRequested), \
                    self.assertRaises(record.StopRequested):
                gate.claim_slot(record.read_state(directory))
            self.assertEqual(menu.task_projection(state).reason, "waiting for a slot")
            self.assertEqual(status._activity(directory, state), ("waiting", gate.slot_line(0)))
            self.assertEqual(gate.slot_note(state), gate.slot_line(0))
            fresh = record.read_state(directory)
            self._refused(fresh, since=10000)
            self.assertEqual(menu.task_projection(fresh).reason, "waiting for disk")
            self.assertEqual(gate.slot_note(fresh), fresh["slot_wait_reason"])

    def test_older_queue_after_play_and_stopped_host_check_cannot_revive_undated_disk(self):
        clock = self._seat_wait(9400)
        disk = "waiting for disk · 2 G free, needs 5 G"
        directory, _ = self._put_queued(
            "acme", 9000, launched_session="fix-api", slot_wait_kind="disk", slot_wait_reason=disk)
        _, peer = self._put_queued("later", 9200)
        queue_file = config.RUNS / ".slots.queue"
        gate._save_queue(0, ["acme"], poller="acme")
        clock.return_value = 9500
        config.set_seat_paused("fix-api", True)
        self.assertFalse(gate.claim_slot(peer))
        clock.return_value = 9600
        config.set_seat_paused("fix-api", False)
        clock.return_value = 9610
        self.assertFalse(gate.claim_slot(peer))
        restored = json.loads(queue_file.read_text())

        def display():
            receipt = record.read_state(directory)
            return (menu.task_projection(receipt).reason, status._activity(directory, receipt)[1],
                    gate.slot_note(receipt))

        expected = ("waiting for a slot", gate.slot_line(0), gate.slot_line(0))
        self.assertEqual(display(), expected)
        with patch.object(config, "followed_session", side_effect=OSError):
            self.assertEqual(display(), expected)
        clock.return_value = 9620
        with patch.object(gate, "_host_admits", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            gate.claim_slot(record.read_state(directory))
        self.assertEqual(display(), expected)
        with patch.object(config, "followed_session", side_effect=OSError):
            self.assertEqual(display(), expected)
        queue_file.write_text(json.dumps(
            {k: restored[k] for k in ("at", "running", "queue", "since", "took", "last_in", "turns")}))
        self.assertEqual(display(), expected)
        # Stopping before the host check after an older peer queue cannot revive the undated refusal.
        clock.return_value = 9625
        with patch.object(gate, "_host_admits", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            gate.claim_slot(record.read_state(directory))
        self.assertEqual(display(), expected)
        # An ordinary confirmed poll renews the refusal without needing a head marker.
        fresh = record.read_state(directory)
        self._refused(fresh, since=9625)
        self.assertNotIn("slot_wait_head", fresh)
        record.save_state(directory, fresh)
        self.assertEqual(display(), ("waiting for disk", f"{disk} · <1m", disk))
        # An empty queue that dropped the paused waiter or an unreadable runs dir stays on a slot wait.
        undated = dict(fresh)
        for key in gate.SLOT_WAIT_CLOCK:
            undated.pop(key, None)
        gate._save_queue(1, [], let_in={"run_id": "later"})
        with patch.object(config, "followed_session", side_effect=OSError):
            self.assertEqual(gate.slot_note(undated), gate.slot_line(0))
        seatless = {k: v for k, v in undated.items() if k != "launched_session"}
        self.assertEqual(gate.slot_note(seatless), disk)
        # A queue snapshot older than the waiter never hides an uninterrupted older receipt.
        for line in ([], ["former"]):
            clock.return_value = 9000
            gate._save_queue(0, line, poller="former")
            for extra in ({}, {"launched_session": "fix-api"}, {"launched_session": "fix-api", "first": True}):
                older_receipt = dict(run_id="fresh", state="queued", slot_waiting=True, queued_at=9700,
                                     slot_wait_kind="disk", slot_wait_reason=disk, **extra)
                self.assertEqual(gate.slot_note(older_receipt), disk)
        clock.return_value = 9625
        gate._save_queue(0, ["later"], poller="later")
        with patch.object(gate, "slot_counts", side_effect=PermissionError("denied")):
            self.assertEqual(gate.slot_note(undated), "waiting for a slot")

    def test_returning_first_needs_its_own_saved_refusal_even_at_the_same_time(self):
        directory, state = self._put_queued("acme", 9000)
        _, later = self._put_queued("later", 9200)
        clock = self.enterContext(patch.object(time, "time", return_value=10000))
        self.enterContext(patch.object(gc, "disk_short", return_value=(2048, 5120)))

        def displace(name):
            path, peer = self._put_queued(name, 9900, first=True)
            self.assertFalse(gate.claim_slot(peer))
            self.assertEqual(gate.slot_queue()[2], [name, "acme", "later"])
            record.save_state(path, dict(peer, state="stopped", slot_waiting=False))

        def displayed():
            task = menu.task_projection(record.read_state(directory))
            return task.reason, task.since

        self._refused(state, since=10000)
        record.save_state(directory, state)
        displace("urgent")
        self._refused(state, since=10000)
        record.save_state(directory, state)
        self.assertEqual(displayed(), ("waiting for disk", 10000))
        displace("rush")
        self.assertFalse(gate.claim_slot(later))  # a peer restores first place
        self.assertEqual(gate.slot_queue()[2], ["acme", "later"])
        with patch.object(gate, "_host_admits", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            gate.claim_slot(record.read_state(directory))
        self.assertFalse(gate.claim_slot(later))
        self.assertEqual(displayed(), ("waiting for a slot", None))

        clock.return_value = 10070
        state = record.read_state(directory)
        self._refused(state, since=10070)
        with patch.object(record, "_write_state", side_effect=OSError), self.assertRaises(OSError):
            record.save_state(directory, state)
        self.assertEqual(displayed(), ("waiting for a slot", None))
        clock.return_value = 10100
        state = record.read_state(directory)
        self._refused(state, since=10100)
        record.save_state(directory, state)
        self.assertEqual(displayed(), ("waiting for disk", 10100))
        self.assertFalse(gate.claim_slot(later))
        self.assertEqual(displayed(), ("waiting for disk", 10100))
        clock.return_value = 10130
        self._refused(state, since=10100)

    def test_refusal_clock_queue_transitions_poll_gap_setup_and_pause(self):
        state_dir = config.HOME / "state"
        state_dir.mkdir(exist_ok=True)
        with patch.object(config, "STATE", state_dir), \
                patch.object(config, "ensure_dirs"), \
                patch.object(gc, "disk_short", return_value=(2048, 5120)), \
                patch.object(time, "time", return_value=10000) as clock:
            config.session_path("fix-api").write_text('{"orchestrator": "fable", "workers": ["opus"]}\n')
            d, state = self._put_queued("acme", 9900, launched_session="fix-api", repo="/tmp/acme")
            _, peer = self._put_queued("first", 9800)
            self.assertFalse(gate.claim_slot(state))
            record.save_state(d, state)
            config.set_seat_paused("fix-api", True)
            clock.return_value = 10030
            self.assertFalse(gate.claim_slot(peer))
            config.set_seat_paused("fix-api", False)
            clock.return_value = 10060
            self._refused(state, since=10060)
            # Newly at the front resets; poll gap while still at the front does not.
            record.save_state(config.RUNS / "first", {**peer, "state": "pass", "slot_waiting": False})
            clock.return_value = 10090
            self._refused(state, since=10090)
            clock.return_value = 10600
            self._refused(state, since=10090)
            self.assertEqual(gate.slot_queue()[3], 10600)
            clock.return_value = 10605
            self._refused(state, since=10090)
            legacy = {key: value for key, value in state.items() if key not in gate.SLOT_WAIT_CLOCK}
            self.assertEqual(status._activity(d, legacy), ("waiting", gate.slot_line(0)))
            legacy["queued_at"] = 10060
            self.assertEqual(status._activity(d, legacy), ("waiting", state["slot_wait_reason"]))
            # Peers can both drop and restore the disk waiter between its own polls.
            record.save_state(d, state)
            later = dict(run_id="later", state="queued", slot_waiting=True, queued_at=10500)
            config.set_seat_paused("fix-api", True)
            clock.return_value = 10610
            self.assertFalse(gate.claim_slot(later))
            self.assertEqual(gate.slot_queue()[2], ["later"])
            self.assertIsNone(menu.task_projection(state).age)
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(None)))
            config.set_seat_paused("fix-api", False)
            self.assertEqual(status._activity(d, state), ("waiting", "waiting for a slot"))
            clock.return_value = 10615
            self.assertFalse(gate.claim_slot(later))
            self.assertEqual(gate.slot_queue()[2:4], (["acme", "later"], 10615))
            self.assertIsNone(menu.task_projection(state).age)
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(0)))
            self.assertEqual(status._activity(d, legacy), ("waiting", gate.slot_line(0)))
            clock.return_value = 10620
            self._refused(state, since=10620)
            self.assertEqual(state["slot_wait_play"]["head"], state["slot_wait_head"])
            self.assertEqual(menu.task_projection(state).age, "<1m")
            # Displaced from first place resets.
            self._put_queued("urgent", 10500, first=True)
            clock.return_value = 10630
            self._refused(state, since=10630)
            # Pause does not backdate to the earlier refusal, and persists while paused.
            config.set_seat_paused("fix-api", True)
            clock.return_value = 10660
            self._refused(state, since=10660)
            clock.return_value = 10690
            self._refused(state, since=10660)
            self.assertEqual(menu.task_projection(state).since, 10660)
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(None) + " · <1m"))
            config.set_seat_paused("fix-api", False)
            # Setup waits off the queue continuously.
            with patch.object(machine_setup, "pending", return_value=True):
                clock.return_value = 10720
                self._refused(state, since=10720)
                clock.return_value = 10750
                self._refused(state, since=10720)
                self.assertEqual(menu.task_projection(state).since, 10720)
                self.assertEqual(status._activity(d, state)[1], state["slot_wait_reason"] + " · <1m")

    def test_refusal_clock_ignores_invalid_intervals_launch_and_resets_on_new_attempt_or_backoff(self):
        with patch.object(gc, "disk_short", return_value=None), \
                patch.object(time, "time", return_value=10000) as clock:
            # Non-refused launch=True does not stamp a refusal clock.
            fresh = {"run_id": "acme", "state": "queued", "slot_waiting": True, "queued_at": 9900}
            self.assertFalse(gate.claim_slot(fresh, readings=HEALTHY, launch=True))
            self.assertFalse({"slot_wait_since", "slot_wait_at"}.intersection(fresh))
            low = {**HEALTHY, "free_mb": 1024}
            for bad in (
                {"slot_wait_since": 10207, "slot_wait_at": 10205},
                {"slot_wait_since": 10000, "slot_wait_at": 10400},
                {"slot_wait_since": float("nan"), "slot_wait_at": 10000},
                {"slot_wait_since": True, "slot_wait_at": 10000},
                {"slot_wait_since": 0, "slot_wait_at": 10000},
                {"slot_wait_since": 10000, "slot_wait_at": 10000, "slot_wait_kind": "disk"},
                {"slot_wait_since": 10000, "slot_wait_at": 10000, "slot_started_at": 10050},
                {"slot_wait_since": 10000, "slot_wait_at": 10000, "queued_at": 10050},
                {"slot_wait_since": 10000, "slot_wait_at": 10000, "queued_at": None, "started_at": 10050},
            ):
                # Keep the head older than the refusal so displacement cannot mask a bad interval.
                clock.return_value = 9900
                gate._save_queue(0, [])
                gate._save_queue(0, ["acme"])
                clock.return_value = 10275
                state = {"run_id": "acme", "state": "queued", "slot_waiting": True, "queued_at": 9900,
                         "slot_wait_reason": "waiting for memory · 1 G free, needs 3 G",
                         "slot_wait_kind": "memory", **bad}
                self.assertFalse(gate.claim_slot(state, readings=low), bad)
                self.assertEqual((state["slot_wait_since"], state["slot_wait_at"]), (10275, 10275), bad)
        # New attempt in wait_for_slot and backoff release in retry_slot both clear the clock.
        directory = config.RUNS / "retry"
        directory.mkdir()
        record.save_state(directory, {"run_id": "retry", "state": "error", "slot_waiting": False,
                                      "slot_wait_since": 10000, "slot_wait_at": 10050, "run_depth": 0,
                                      "slot_wait_play": {"edge": 9950}})
        seen = {}
        def stop_on_claim(st):
            seen.update(st)
            raise record.StopRequested("stop")
        with patch.object(record, "process_active", return_value=False), \
                patch.object(gate, "claim_slot", side_effect=stop_on_claim), \
                self.assertRaises(record.StopRequested):
            gate.wait_for_slot(directory)
        self.assertFalse({"slot_wait_since", "slot_wait_at", "slot_wait_play"}.intersection(seen))
        record.save_state(directory, {"run_id": "retry", "state": "running", "slot_waiting": False,
                                      "slot_started_at": 10000, "slot_wait_since": 9900, "slot_wait_at": 9950,
                                      "slot_wait_play": {"edge": 9800}, "transient_wait": {"pid": 1}})
        with record.record(directory) as receipt:
            pass
        with patch.object(gate, "wait_for_slot"), \
                retry_slot.released(receipt, lambda *a, **kw: None):
            parked = record.read_state(directory)
            self.assertFalse({"slot_wait_since", "slot_wait_at", "slot_wait_play"}.intersection(parked))

    def test_second_pause_between_polls_dates_itself_and_old_or_bad_edges_never_overstate(self):
        state_dir = config.HOME / "state"
        state_dir.mkdir(exist_ok=True)
        with patch.object(config, "STATE", state_dir), \
                patch.object(config, "ensure_dirs"), \
                patch.object(gc, "disk_short", return_value=(2048, 5120)), \
                patch.object(time, "time", return_value=8100) as clock:
            config.save_session(config.load(), "fix-api", "fable", ["opus"])
            d, state = self._put_queued("acme", 8000, started_at=8000, launched_session="fix-api")
            _, peer = self._put_queued("first", 7000)
            config.set_seat_paused("fix-api", True)
            self.assertIs(json.loads(config.session_path("fix-api").read_text())["seat_paused"], True)
            self._refused(state, since=8100)
            record.save_state(d, state)
            # Play and a second Pause with peer polls between them never revive the first pause's age.
            for clock.return_value, paused in ((8120, False), (8240, True)):
                config.set_seat_paused("fix-api", paused)
                self.assertFalse(gate.claim_slot(peer))
                self.assertEqual("acme" in gate.slot_queue()[2], not paused)
            before = menu.task_projection(state)
            self.assertEqual((before.reason, before.since, before.age), ("paused", None, None))
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(None)))
            clock.return_value = 8250
            self._refused(state, since=8250)
            self.assertEqual(menu.task_projection(state).age, "<1m")
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(None) + " · <1m"))
            # Repeated clicks with the same value preserve the edge and keep a stable age.
            clock.return_value = 8311
            config.set_seat_paused("fix-api", True)
            self.assertEqual(json.loads(config.session_path("fix-api").read_text())["seat_paused_at"], 8240)
            self.assertEqual(menu.task_projection(state).age, "1m")
            self.assertEqual(status._activity(d, state), ("waiting", gate.slot_line(None) + " · 1m"))
            clock.return_value = 8320
            self._refused(state, since=8250)
            # Play and Pause without any peer polling still drop the old pause's age.
            clock.return_value = 8330
            config.set_seat_paused("fix-api", False)
            clock.return_value = 8350
            config.set_seat_paused("fix-api", False)
            self.assertEqual(json.loads(config.session_path("fix-api").read_text())["seat_paused_at"], 8330)
            clock.return_value = 8400
            config.set_seat_paused("fix-api", True)
            self.assertIsNone(menu.task_projection(state).age)
            clock.return_value = 8410
            self._refused(state, since=8410)
            # A pause predating the task bounds the refusal without overstating the task's own wait.
            _, later = self._put_queued("later", 9000, started_at=9000, launched_session="fix-api")
            clock.return_value = 9050
            self.assertEqual((menu.task_projection(later).reason, menu.task_projection(later).age), ("paused", None))
            clock.return_value = 9100
            self._refused(later, since=9100)
            self.assertEqual((menu.task_projection(later).since, menu.task_projection(later).age), (9100, "<1m"))
            clock.return_value = 9165
            self._refused(later, since=9100)
            self.assertEqual(menu.task_projection(later).age, "1m")
            # Missing, invalid or future pause edges keep unknown age and do not carry an old refusal.
            seat_path = config.session_path("fix-api")
            raw = json.loads(seat_path.read_text())
            for bad_edge in (None, True, 0, -5, "8400", 10 ** 400, 9300):
                copy_raw = {k: v for k, v in raw.items() if k != "seat_paused_at"}
                if bad_edge is not None:
                    copy_raw["seat_paused_at"] = bad_edge
                seat_path.write_text(json.dumps(copy_raw))
                clock.return_value = 9200
                self.assertIsNone(menu.task_projection(later).age, bad_edge)
                self._refused(later, since=9200)
            # An unavailable pause-date reader never disturbs peer or paused admission, while stops propagate.
            seat_path.write_text(json.dumps(raw))
            clock.return_value = 9250
            self._refused(later, since=9200)
            with patch.object(config, "seat_paused_at", side_effect=AttributeError("unavailable")) as reader:
                self.assertFalse(gate.claim_slot(peer))
                self.assertEqual((peer["slot_wait_kind"], gate.slot_queue()[2]), ("disk", ["first"]))
                reader.assert_not_called()
                clock.return_value = 9260
                self._refused(later, since=9260)
                self.assertEqual(later["slot_wait_kind"], "paused")
                self.assertEqual((menu.task_projection(later).reason, menu.task_projection(later).age), ("paused", None))
            for stop in (record.StopRequested, gitcall.Stopped):
                with patch.object(config, "seat_paused_at", side_effect=stop), self.assertRaises(stop):
                    gate.claim_slot(later)


if __name__ == "__main__":
    unittest.main()
