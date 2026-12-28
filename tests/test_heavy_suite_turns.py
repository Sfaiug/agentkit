"""Only the heavy suite takes a host-wide turn, counted from live headroom.  Offline.

A temporary HOME, fake run records and short shell commands; readings are injected
through AK_HOST_READINGS, never read off the real machine.  Nothing here touches
the real ~/.agentkit or any real process.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import errno
import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from fixtures.sandbox import account_home
from agentkit import gate, gitcall, host, config, worker
from agentkit import record as run_record

ACME = "/home/fixture/code/acme"
WIDGET = "/home/fixture/code/widget"
SMALL = {"cpus": 8, "load": 0, "free_mb": 8192, "mem_total_mb": 16384,
         "slice_cpu_quota": 8, "slice_cpu_used": 0,
         "slice_memory_used_mb": 0, "slice_memory_high_mb": 4100}
LARGE = {"cpus": 16, "load": 0, "free_mb": 16384, "mem_total_mb": 32768,
         "slice_cpu_quota": 16, "slice_cpu_used": 0,
         "slice_memory_used_mb": 0, "slice_memory_high_mb": 8200}
SATURATED = {"cpus": 16, "load": 0, "free_mb": 8200, "mem_total_mb": 32768,
             "slice_cpu_quota": 1, "slice_cpu_used": 1,
             "slice_memory_used_mb": 900, "slice_memory_high_mb": 1000}


class Gate(threading.Thread):
    """One `run_done_when` in a thread of its own, its result or its exception kept."""

    def __init__(self, case, name, repo, cmds, heavy=True, **kw):
        super().__init__(daemon=True)
        self.run_dir = case.record(name, repo)
        self.logs, self.result, self.error = [], None, None
        self.args = (cmds, case.root, self.run_dir / "donewhen.log", set())
        self.kw = {"log": self.logs.append, "run_dir": self.run_dir,
                   "heavy": heavy, **kw}

    def run(self):
        try:
            self.result = gate.run_done_when(*self.args, **self.kw)
        except BaseException as exc:      # noqa: BLE001 -- the test reads it
            self.error = exc

    def waited(self):
        return any(line.startswith("done-when: waiting for a heavy suite turn")
                   for line in self.logs)


class HeavySuiteTurns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-heavy-suite-turns-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(account_home(self.root))
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        # a worker running this file carries its run's marker, which a killed command
        # would end, and the suites' AK_MAX_RUNS=0, under which no suite takes a turn; the
        # line's checker runs it at the top CPU weight, where a turn samples the real slice
        # beside the injected readings: in no cgroup it samples none
        self.stack.enter_context(patch.dict(os.environ, {"HOME": str(self.root),
                                                          "AGENTKIT_RUN": "", "AK_PARENT_RUN": "",
                                                          "AK_RUN_LOG": "", "AK_RUN_DEPTH": "0",
                                                          "AK_CGROUP_FILE": str(self.root / "no-cgroup")}))
        os.environ.pop("AK_MAX_RUNS", None)
        os.environ.pop("AK_MIN_FREE_MB", None)
        os.environ.pop("AK_HOST_READINGS", None)
        os.environ.pop("AK_HEAVY_TURN", None)    # a landing suite's piece holds a turn
        # nor its cgroup: a landing check runs this file at the top CPU weight
        self.stack.enter_context(patch.object(host, "process_cgroup", return_value=None))
        self.stack.enter_context(patch.object(gitcall, "dirty_paths", return_value=[]))
        self.stack.enter_context(patch.object(gate, "GATE_POLL", 0.05))
        # what gate ages by this clock never ages by how long its Git took on a loaded host
        self.clock = self.stack.enter_context(patch.object(gate, "time", Clock(time.sleep)))
        self.clock.monotonic = lambda: 0
        self.stack.enter_context(patch.object(worker, "ACTIVITY_POLL", 0.05))
        config.RUNS.mkdir(parents=True)
        config.HOME.mkdir()
        gitcall.git(self.root, "init", "-q")
        self.marks = self.root / "marks"
        self.marks.touch()

    def gates(self, count):
        (config.HOME / config.CONFIG_NAME).write_text(f"max_gates = {count}\n")

    def record(self, name, repo):
        """A running run's record, this process its loop, of `repo`."""
        directory = config.RUNS / name
        directory.mkdir()
        run_record.save_state(directory, {"run_id": name, "title": name, "state": "running",
                                   "verdict": None, "repo": repo, **run_record.process_owner(),
                                   "started_at": time.time(), "round_summaries": []})
        return directory

    def mark(self, word, seconds=0):
        return f"echo {word} >> {shlex.quote(str(self.marks))}; sleep {seconds}"

    def until(self, check, what, seconds=20):
        deadline = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), deadline, f"timed out waiting for {what}")
            time.sleep(0.02)

    def spare(self, command=None):
        return gate.spare_turn(self.root, self.root / "spare.log", command)

    def spare_elsewhere(self, command=None):
        """Whether another thread is given a spare turn now."""
        def take():
            with self.spare(command) as env:
                return env is not None
        with ThreadPoolExecutor(1) as other:
            return other.submit(take).result()

    def ordinary(self, command=None):
        return gate.gate_turn(None, self.root / "gate.log", None, command, self.root,
                              context={"repo": str(self.root)})

    def readings(self, **changed):
        return patch.dict(os.environ, AK_HOST_READINGS=json.dumps({**LARGE, **changed}))

    def test_a_spare_turn_is_one_turn_and_goes_on_any_exit(self):
        self.gates(2)
        with self.readings():
            with self.ordinary():
                with self.spare() as nested:
                    self.assertIsNone(nested)
                self.assertEqual(gate.suite_env()["AK_HEAVY_TURN"], "1")
            for name in ("away", "here"):    # its suite is on a helper, or was refused by one
                with patch.object(gate._GATE_HELD, name, "helper", create=True), \
                        self.spare() as nested:
                    self.assertIsNone(nested)
            for held in ({"AK_HEAVY_TURN": "1"}, {"AK_MAX_RUNS": "0"}):
                with patch.dict(os.environ, held), self.spare() as nested:
                    self.assertIsNone(nested)
            for error in (OSError, config.Error, run_record.StopRequested, KeyboardInterrupt):
                with self.assertRaises(error), self.spare() as env:
                    self.assertEqual(env, gate.suite_env())
                    self.assertEqual(len(gate._heavy_held()), 1)
                    # the pin's second turn is an ordinary check's still
                    gate._acquire_gate_turn(None, self.root / "gate.log", None,
                                            context={"repo": WIDGET}, wait=False).release()
                    raise error()
                self.assertNotIn("AK_HEAVY_TURN", gate.suite_env())
                self.assertEqual(gate._heavy_held(), [])
            with self.spare():
                gate.release_turn()    # let go early, as a check does before a fixer
                self.assertEqual(gate._heavy_held(), [])

    def test_a_spare_turn_yields_to_every_waiter_and_to_a_stop(self):
        directory = self.record("waiting", WIDGET)
        with self.readings():
            for since in (time.time() - 10, time.time() + 10):
                gate.mark_gate_wait(directory, WIDGET, since)
                self.assertFalse(self.spare_elsewhere())
            gate.mark_gate_wait(directory, None)
            self.assertTrue(self.spare_elsewhere())
            # one that starts waiting once the spare looked goes first too
            with patch.object(gate, "_gate_waiter_before", side_effect=[False, True]):
                self.assertFalse(self.spare_elsewhere())
            self.assertEqual(gate._heavy_held(), [])
            with patch.dict(os.environ, {worker.RUN_MARKER: f"{directory}/background"}):
                self.assertTrue(self.spare_elsewhere())
                with (directory / run_record.RECOVERY_LOCK).open("a") as stopping:
                    fcntl.flock(stopping, fcntl.LOCK_EX)
                    self.assertFalse(self.spare_elsewhere())
                refresh = config.min_free_mb

                def stopped(*args, **kw):    # as the settings are read, inside the lock
                    run_record.save_state(directory, {**run_record.read_state(directory),
                                                      "state": "stopped"})
                    return refresh(*args, **kw)
                with patch.object(config, "min_free_mb", stopped), \
                        self.assertRaises(run_record.StopRequested), self.spare():
                    self.fail("a stopped run took a turn")
            self.assertEqual(gate._heavy_held(), [])

    def test_a_spare_turn_needs_its_checkout_permission_and_fresh_room(self):
        with self.readings():
            for setting in ('work = ["turns"]', 'work = "bad"', "max_gates = 0", ""):
                (config.HOME / config.CONFIG_NAME).write_text(setting)
                with self.subTest(setting=setting):
                    self.assertEqual(self.spare_elsewhere(), not setting)
            for answers in ([False], [True, False]):    # gone at first, or while sampling
                with patch.object(gitcall, "registered_checkout", side_effect=answers):
                    self.assertFalse(self.spare_elsewhere())
            now = iter((0, gate.GATE_POLL + 1))
            with patch.object(self.clock, "monotonic", lambda: next(now)):
                self.assertFalse(self.spare_elsewhere())

    def test_a_spare_turn_counts_only_prices_their_holders_vouch_for(self):
        self.gates(3)
        config.STATE.mkdir()
        command = ': "$AK_SHARD"'
        with patch.object(gitcall, "main_checkout", return_value=str(self.root)):
            gate.suite_cost(command, self.root, None)[0].write_text('{"cpus": 1.6, "mem_mb": 600}')
            with self.readings(check_cpu_limit=2):
                with self.spare(command):    # one turn at its price, even for a suite in pieces
                    self.assertEqual(gate._heavy_held(), [(1.6, 600, None, 0)])
                # beside 0.7 cores it fits at 0.7 and not at 1.6
                for asked, fits in ((None, True), (command, False)):
                    with self.ordinary():
                        self.assertEqual(self.spare_elsewhere(asked), fits)
                with gate.gate_lock(ACME, 0).open("a") as older:    # its price is a dead holder's
                    fcntl.flock(older, fcntl.LOCK_EX)
                    self.assertEqual(gate._heavy_held(), [(0.7, 410, None, 0)])
                    self.assertFalse(self.spare_elsewhere())
                full = OSError(errno.ENOSPC, "full")
                with patch.object(os, "write", side_effect=full):    # its own price unsaid
                    self.assertFalse(self.spare_elsewhere())
                self.assertEqual(gate._heavy_held(), [])
                # a turn kept at another price: neither the write nor, at worst, the unlock works
                for failing in ((), ("lockf",)):
                    with gate.gate_lock(ACME, 0).open("a") as kept, ExitStack() as faults:
                        fcntl.flock(kept, fcntl.LOCK_EX)
                        self.assertTrue(gate._say_cost(kept, (0.7, 410)))
                        for name in failing:
                            faults.enter_context(patch.object(fcntl, name, side_effect=full))
                        with patch.object(os, "ftruncate", side_effect=full):
                            self.assertFalse(gate._say_cost(kept, (1.6, 600)))
                        faults.close()
                        self.assertFalse(self.spare_elsewhere())

    def test_simultaneous_spare_turns_take_one_core_once_and_never_wait(self):
        self.gates(4)
        sampled, holding = (threading.Barrier(4, timeout=60) for _ in range(2))
        read, flock = gate._run_readings, fcntl.flock

        def together(**modes):
            readings = read(**modes)
            if not modes.get("memory_only"):    # that one is read inside the lock, one at a time
                sampled.wait()
            return readings

        def take(_):
            with self.spare() as env:
                holding.wait()
                return env is not None

        def never_waits(file, flags):
            self.assertTrue(flags & (fcntl.LOCK_NB | fcntl.LOCK_UN), "a spare turn waited")
            return flock(file, flags)
        with self.readings(cpu_groups=[[1, 0]]):
            # an admission finding the lock taken gets none, so let each one through in turn
            admitting, costs = threading.Lock(), gate._place_costs

            @contextmanager
            def in_turn(wait=True):
                with admitting, costs(wait):
                    yield
            with patch.object(gate, "_run_readings", together), \
                    patch.object(gate, "_place_costs", in_turn), ThreadPoolExecutor(4) as callers:
                self.assertEqual(sorted(callers.map(take, range(4))), [False] * 3 + [True])
            with gate._place_costs(), patch.object(fcntl, "flock", never_waits), \
                    self.spare() as busy:
                self.assertIsNone(busy)

    def test_a_light_check_runs_while_all_turns_are_taken(self):
        self.gates(1)
        with gate.gate_lock(ACME, 0).open("a") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            light = Gate(self, "light", ACME, [self.mark("light")], heavy=False)
            light.start()
            light.join(300)
            self.assertIsNone(light.error, light.error)
            self.assertTrue(light.result[0], light.result[1])
            self.assertFalse(light.waited(), light.logs)
            self.assertEqual(gate.gate_turn_note(run_record.read_state(light.run_dir)), "")
        self.assertEqual(self.marks.read_text(), "light\n")

    def test_more_headroom_allows_more_suites(self):
        small = gate.derived_heavy_limit(dict(SMALL))
        large = gate.derived_heavy_limit(dict(LARGE))
        self.assertEqual(large, 2 * small)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SMALL)}):
            self.assertIn(f"heavy suites: {small} at once (derived)",
                          gate.host_status_line())

    def test_an_opted_in_suite_holds_one_turn_per_piece(self):
        directory = self.record("pieces", ACME)
        command = 'echo "$AK_SHARD"'
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SMALL)}):
            expected = gate.derived_heavy_limit(SMALL, running=0)
            with gate.gate_turn(directory, directory / "gate.log", None, command, self.root):
                self.assertEqual(len(gate._heavy_held()), expected)
                self.assertEqual(len(gate._GATE_HELD.hold.slots), expected)
                gate._GATE_HELD.hold.alone()
                self.assertEqual(len(gate._heavy_held()), 1)
            self.assertEqual(len(gate._heavy_held()), 0)

    def test_failed_pool_growth_leaves_probed_turn_free_while_original_runs(self):
        directory = self.record("pieces", ACME)
        free = gate.gate_lock(ACME, 1)
        free.touch()
        open_path = Path.open

        def limited(path, *args, **kwargs):
            if path == gate.gate_lock(ACME, 2):
                # Older suites can try the slot without taking the cost lock.
                with open_path(free, "a") as check, self.assertRaises(BlockingIOError):
                    fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise OSError(errno.EMFILE, "open limit reached")
            return open_path(path, *args, **kwargs)

        with patch.object(gate, "_room_readings", side_effect=[SATURATED, SMALL]):
            hold = gate._acquire_gate_turn(directory, directory / "gate.log", None,
                                           'echo "$AK_SHARD"', self.root, wait=False)
            self.addCleanup(hold.release)
            original = hold.take(lambda: False)
            with patch.object(Path, "open", limited), self.assertRaises(OSError) as error:
                hold.take(lambda: False)
        self.assertEqual(error.exception.errno, errno.EMFILE)
        self.assertFalse(hold.taking.locked())
        with free.open("a") as check:
            fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with Path(original.name).open("a") as check, self.assertRaises(BlockingIOError):
            fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_a_turn_shed_after_the_probe_is_locked_again_when_taken(self):
        directory = self.record("pieces", ACME)
        with patch.dict(os.environ, AK_HOST_READINGS="{}"), \
                patch.object(gate, "derived_heavy_limit", return_value=2) as limit:
            hold = gate._acquire_gate_turn(directory, directory / "gate.log", None,
                                           'echo "$AK_SHARD"', self.root, wait=False)
            self.addCleanup(hold.release)
            hold.take(lambda: False)
            finishing = hold.idle[0]
            # The shed closes its handle; a duplicate delays the unlock until admission has probed.
            delayed = os.fdopen(os.dup(finishing.fileno()), "a")
            with patch.object(fcntl, "flock"):
                hold.shed()
            # Its probe counted it held: room for one more selects it in this look, locked again.
            limit.side_effect = lambda *_args, **_kw: delayed.close() or 3
            self.assertEqual(hold.take(lambda: False).name, finishing.name)
        self.assertTrue(finishing.closed)
        self.assertEqual(len(gate._heavy_held()), 2)

    def test_red_pieces_going_again_whole_hold_a_turn_each_then_none(self):
        # three fit, so six pieces; two fail their first go, naming no test, and go again whole
        directory = self.record("reds", ACME)
        command = ': "$AK_SHARD"'
        goes, held, both = Counter(), [], threading.Barrier(2, timeout=30)

        def boxed(cmd, limit, *, env, **_kw):
            shard = env["AK_SHARD"]
            goes[shard] += 1
            if goes[shard] == 2:    # each reads the turns held while both run
                both.wait()
                held.append(len(gate._heavy_held()))
                both.wait()
            return int(shard in ("1/6", "2/6") and goes[shard] == 1), "", False

        readings = {**SMALL, "slice_memory_high_mb": 1300}
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}), \
                patch.object(worker, "boxed", side_effect=boxed), \
                gate.gate_turn(directory, directory / "gate.log", None, command, self.root):
            code = gate.run_suite(command, 30, cwd=self.root, activity=directory / "live.log",
                                  output=BytesIO(), run_dir=directory)[0]
            self.assertEqual((code, held, len(gate._heavy_held())), (0, [2, 2], 0))

    def test_a_second_go_that_raises_ends_the_suite_at_once(self):
        # as above, but 2/6's second go raises, as starting a process can with none left, once
        # side by side with 1/6's: the suite ends with it, never leaving 1/6's place, the one it
        # waits on first, to wait for 2/6 until the limit; its clock moves once the go raised
        directory = self.record("raises", ACME)
        command = ': "$AK_SHARD"'
        goes, both, started, raised = Counter(), threading.Barrier(2, timeout=5), \
            threading.Event(), threading.Event()
        looks = []

        class Pool(ThreadPoolExecutor):
            def submit(self, *args, **kw):
                future = super().submit(*args, **kw)
                if self._max_workers == 2:    # the second goes' first place has taken 1/6
                    started.wait(5)
                return future

        def boxed(cmd, limit, *, env, **_kw):
            shard = env["AK_SHARD"]
            goes[shard] += 1
            if goes[shard] == 1:
                return int(shard in ("1/6", "2/6")), "", False
            started.set()
            both.wait()
            if shard == "1/6":
                return 0, "", False
            raised.set()
            raise OSError(errno.EAGAIN, "no process left")

        def monotonic():
            if raised.is_set():
                looks.append(1)
            return len(looks)

        readings = {**SMALL, "slice_memory_high_mb": 1300}
        clock = SimpleNamespace(monotonic=monotonic, time=time.time, sleep=time.sleep)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}), \
                patch.object(worker, "boxed", side_effect=boxed), \
                gate.gate_turn(directory, directory / "gate.log", None, command, self.root), \
                patch.object(gate, "ThreadPoolExecutor", Pool), \
                patch.object(gate, "GATE_POLL", 0.001), patch.object(gate, "time", clock), \
                self.assertRaises(OSError):
            gate.run_suite(command, 100, cwd=self.root, activity=directory / "live.log",
                           output=BytesIO(), run_dir=directory)
        self.assertLess(len(looks), 100)

    def test_headroom_admits_a_fifth_suite_with_four_running(self):
        for resource, readings in (
                ("cpu", {**SMALL, "slice_cpu_used": 2.8 + 3}),
                ("memory", {**SMALL, "slice_memory_used_mb": 2870})):
            with self.subTest(resource=resource), ExitStack() as holders:
                holders.enter_context(patch.dict(os.environ, {
                    "AK_HOST_READINGS": json.dumps(readings)}))
                holders.enter_context(patch.object(gate.time, "sleep", side_effect=
                    AssertionError("headroom for three more suites must admit a fifth")))
                for index in range(4):
                    holder = holders.enter_context(gate.gate_lock(ACME, index).open("a"))
                    fcntl.flock(holder, fcntl.LOCK_EX)
                directory = self.record(resource, WIDGET)
                hold = gate._acquire_gate_turn(directory, directory / "donewhen.log", None)
                self.assertIsNotNone(hold)
                hold.release()

    def test_status_counts_held_turns(self):
        caller = self.root / "caller"
        home = caller / ".agentkit"
        runs = home / "runs"
        runs.mkdir(parents=True)
        with patch.object(config, "HOME", home), patch.object(config, "RUNS", runs), \
                patch.dict(os.environ, {"HOME": str(caller)}), ExitStack() as holders:
            for index in (0, 1, 5, 9):
                holder = holders.enter_context(gate.gate_lock(ACME, index).open("a"))
                fcntl.flock(holder, fcntl.LOCK_EX)
            gate.gate_lock(ACME, 10).touch()
            for name, readings, pinned, expected in (
                    ("cpu", {**SMALL, "slice_cpu_used": 5.8}, "", 7),
                    ("memory", {**SMALL, "slice_memory_used_mb": 2870}, "", 7),
                    ("saturated", SATURATED, "", 4),
                    ("bad-config", {**SMALL, "slice_cpu_used": 5.8}, 'max_gates = "bad"', 7),
                    ("pinned", SMALL, "max_gates = 2", 2),
                    ("uncapped", SMALL, "max_gates = 0", 0)):
                with self.subTest(name=name), patch.dict(os.environ, {
                        "AK_HOST_READINGS": json.dumps(readings)}):
                    (home / config.CONFIG_NAME).write_text(pinned)
                    status = (f"{expected} at once ({'pinned' if name == 'pinned' else 'derived'})"
                              if expected else "no cap (pinned)")
                    status_line = gate.host_status_line().splitlines()[-1]
                    self.assertEqual(status_line, f"heavy suites: {status}")
            holders.close()
            (home / config.CONFIG_NAME).write_text("")
            self.assertEqual(gate.derived_heavy_limit(SMALL), 10)

    def test_either_resource_below_one_suite_waits_with_one_running(self):
        for resource, readings in (
                ("cpu", {**SMALL, "slice_cpu_used": 8}),
                ("memory", {**SMALL, "slice_memory_used_mb": 4100 - 409})):
            with self.subTest(resource=resource), \
                    patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}), \
                    gate.gate_lock(ACME, 0).open("a") as holder, \
                    patch.object(gate.time, "sleep", side_effect=InterruptedError):
                fcntl.flock(holder, fcntl.LOCK_EX)
                directory = self.record(resource, WIDGET)
                log_path = directory / "donewhen.log"
                with self.assertRaises(InterruptedError):
                    gate._acquire_gate_turn(directory, log_path, None)
                self.assertEqual(log_path.read_text(),
                                 "waiting for a heavy suite turn · 1 running · 0 more fit\n")

    def test_waiting_line_uses_each_admission_reading(self):
        directory = self.record("waiter", WIDGET)
        log_path = directory / "donewhen.log"
        seen = []
        def poll(_seconds):
            seen.append(log_path.read_text())
            if len(seen) == 3:
                raise InterruptedError
        with ExitStack() as holders:
            for index in range(4):
                holder = holders.enter_context(gate.gate_lock(ACME, index).open("a"))
                fcntl.flock(holder, fcntl.LOCK_EX)
            with patch.object(host, "host_readings", side_effect=[
                    {**SMALL, "slice_cpu_used": used} for used in (5.8, 6.6, 8)]) as readings, \
                    patch.object(gate, "_gate_waiter_before", return_value=True), \
                    patch.object(gate.time, "sleep", side_effect=poll):
                with self.assertRaises(InterruptedError):
                    gate._acquire_gate_turn(directory, log_path, None)
            self.assertEqual(readings.call_count, 3)
        self.assertEqual(seen, [f"waiting for a heavy suite turn · 4 running · {more} more fit\n"
                                for more in (3, 2, 0)])

    def test_sampling_headroom_leaves_free_slots_unlocked(self):
        for name, config_text in (("derived", ""), ("fallback", 'max_gates = "bad"')):
            (config.HOME / config.CONFIG_NAME).write_text(config_text)
            for running in (0, 1):
                with self.subTest(config=name, running=running), ExitStack() as holders:
                    for index in range(6):
                        gate.gate_lock(ACME, index).touch()
                    if running:
                        holder = holders.enter_context(gate.gate_lock(ACME, 0).open("a"))
                        fcntl.flock(holder, fcntl.LOCK_EX)
                    directory = self.record(f"{name}-{running}", WIDGET)
                    log_path = directory / "donewhen.log"
                    def sample(**_kw):
                        self.assertEqual(len(gate._heavy_held()), running)
                        self.assertEqual(gate.derived_heavy_limit(SATURATED), 1)
                        return SATURATED
                    with patch.object(host, "host_readings", side_effect=sample) as readings, \
                            patch.object(gate.time, "sleep", side_effect=InterruptedError):
                        if running:
                            with self.assertRaises(InterruptedError):
                                gate._acquire_gate_turn(directory, log_path, None)
                            self.assertEqual(log_path.read_text(),
                                "waiting for a heavy suite turn · 1 running · 0 more fit\n")
                        else:
                            hold = gate._acquire_gate_turn(directory, log_path, None)
                            self.assertIsNotNone(hold)
                            hold.release()
                        self.assertEqual(readings.call_count, 1)

    def test_a_saturated_slice_waits_yet_one_turn_is_always_free(self):
        self.assertEqual(gate.derived_heavy_limit(dict(SATURATED)), 1)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SATURATED)}):
            first = Gate(self, "one", ACME, [self.mark("start", 1), self.mark("end")])
            second = Gate(self, "two", WIDGET, [self.mark("queued")])
            first.start()
            self.until(lambda: "start" in self.marks.read_text(),
                       "the first suite to take the one turn")
            second.start()
            gate_log = second.run_dir / "donewhen.log"
            self.until(lambda: gate_log.is_file() and gate_log.read_text() ==
                       "waiting for a heavy suite turn · 1 running · 0 more fit\n",
                       "the second suite to wait")
            self.assertEqual(gate.gate_turn_note(run_record.read_state(second.run_dir)),
                             "waiting for a heavy suite turn")
            first.join(300)
            second.join(300)
            self.assertIsNone(first.error, first.error)
            self.assertIsNone(second.error, second.error)
            self.assertFalse(first.waited(), first.logs)
            self.assertTrue(second.waited(), second.logs)
            self.assertEqual(self.marks.read_text(), "start\nend\nqueued\n")

    def test_a_waiter_picks_up_a_changed_limit_on_its_next_poll(self):
        self.gates(1)
        with gate.gate_lock(ACME, 0).open("a") as holder, \
                patch.object(host, "host_readings", side_effect=
                    AssertionError("a pinned limit needs no host reading")):
            fcntl.flock(holder, fcntl.LOCK_EX)
            waiter = Gate(self, "waiter", ACME, [self.mark("waiter")])
            waiter.start()
            self.until(lambda: gate.gate_turn_note(run_record.read_state(waiter.run_dir) or {}),
                       "the waiter to mark its wait")
            self.gates(2)
            waiter.join(300)
            self.assertIsNone(waiter.error, waiter.error)
            self.assertTrue(waiter.result[0], waiter.result[1])
            self.assertTrue(waiter.waited(), waiter.logs)
        self.assertEqual(self.marks.read_text(), "waiter\n")

    def test_a_shrinking_limit_counts_holders_beyond_its_prefix(self):
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SATURATED)}):
            self.assertEqual(gate.derived_heavy_limit(), 1)
            # two suites ran at limit 2; one finished, freeing slot 0, while the
            # other still holds slot 1 -- a saturated limit of 1 admits none more
            with gate.gate_lock(ACME, 0).open("a"):
                pass
            with gate.gate_lock(ACME, 1).open("a") as holder:
                fcntl.flock(holder, fcntl.LOCK_EX)
                third = Gate(self, "three", ACME, [self.mark("third")])
                third.start()
                self.until(lambda: gate.gate_turn_note(
                    run_record.read_state(third.run_dir) or {}),
                    "the third suite to wait on the saturated turn")
                self.assertNotIn("third", self.marks.read_text())
            third.join(300)
            self.assertIsNone(third.error, third.error)
            self.assertTrue(third.waited(), third.logs)
            self.assertEqual(self.marks.read_text(), "third\n")

    def test_a_pinned_max_gates_holds(self):
        self.gates(2)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SATURATED)}):
            self.assertIn("heavy suites: 2 at once (pinned)", gate.host_status_line())
            first = Gate(self, "one", ACME, [self.mark("one", 1)])
            second = Gate(self, "two", WIDGET, [self.mark("two")])
            first.start()
            self.until(lambda: "one" in self.marks.read_text(),
                       "the first suite to start")
            second.start()
            second.join(300)
            first.join(300)
            self.assertIsNone(first.error, first.error)
            self.assertIsNone(second.error, second.error)
            self.assertFalse(first.waited(), first.logs)
            self.assertFalse(second.waited(), second.logs)
            self.assertEqual(self.marks.read_text(), "one\ntwo\n")


if __name__ == "__main__":
    unittest.main()
