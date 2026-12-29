"""A CPU-starved ordinary launch at the front rechecks at most once per SLOT_POLL when
`host.idle_reading` averages at least a tenth of nominal CPU idle across one probe step, and one
refused for load above a pinned maximum when `os.getloadavg` reads at or below that maximum.
One refused for memory rechecks when reservations expire or available memory recovers.
Offline: fake clocks, temporary Sandbox home, real gate admission and history accounting."""

import fcntl, json, os, sqlite3, sys, unittest
from contextlib import closing
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gate, history, host, record, run, waiter, worker

START, TICKS, BOOT = 10_000.0, 100, 3600 * 10**9
SMALL = {"free_mb": 1433.6, "mem_total_mb": 2048, "cpus": 2, "load": 0.2, "slice_memory_pressure": 0}
LARGE = {"free_mb": 50_000.0, "mem_total_mb": 65_536, "cpus": 64, "load": 4.0, "slice_memory_pressure": 0}
HOST = {"free_mb": 8192.0, "mem_total_mb": 16_384, "cpus": 8, "load": 1.0, "slice_memory_pressure": 0}
STARVED = {**HOST, "building_cpu_used": 1, "building_cpu_waited": 4}
LOADED = {**HOST, "load": 10.0}
# Two runs that may each take 200 more leave neither the reserve nor the unit room for a third.
AMPLE = {"free_mb": 4000, "mem_total_mb": 5000, "cpus": 2, "load": 0.2, "slice_memory_pressure": 0}
SHORT, ROOMY = {**AMPLE, "free_mb": 1250}, {**AMPLE, "free_mb": 90_000, "mem_total_mb": 100_000}
UNIT = {**AMPLE, "slice_memory_used_mb": 2750, "slice_memory_high_mb": 3000}
FAST = lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4))


class FakeClock:
    def __init__(self, on_sleep=FAST):
        self.wall = self.mono = START
        self.boot_ns, self.idle_ticks, self.clk_tck, self.sleeps, self._on_sleep = BOOT, 500_000, TICKS, [], on_sleep
        self.reads = 0

    def _read(self, now):
        # Every wait here loops on this clock, so one that never ends fails instead of hanging the
        # file; the longest that does end reads it under 40 times.
        self.reads += 1
        if self.reads > 1000:
            raise AssertionError("it waits without end")
        return now

    time, monotonic = (lambda self: self._read(self.wall)), (lambda self: self._read(self.mono))
    monotonic_ns = lambda self: round(self._read(self.mono) * 10**9)
    reading = lambda self: host.IdleReading(self.boot_ns, self.idle_ticks, self.clk_tck)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._on_sleep(self, seconds)

    def advance(self, seconds, *, idle_ticks=0):
        self.wall, self.mono = self.wall + seconds, self.mono + seconds
        self.boot_ns, self.idle_ticks = self.boot_ns + round(seconds * 10**9), self.idle_ticks + idle_ticks


class CapacityCpuWake(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {}))
        for var in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_HOST_READINGS", gate._CPU_RETRY_ENV):
            os.environ.pop(var, None)
        self.enterContext(patch.object(gate, "SLOT_POLL", 30.0))
        self.enterContext(patch.object(gate, "STARTING", 180.0))
        self.enterContext(patch.object(history, "recent_peak_rss_mb", return_value=200.0))
        self.enterContext(patch.object(gate.orch, "run_slice_cgroup", lambda: self.root / "no-runs"))
        self.meminfo = self.root / "meminfo"

        def unlocked(name, read=host.memory_mb):
            self.check_unlocked()
            return read(name, self.meminfo)

        self.memory = self.enterContext(patch.object(host, "memory_mb", side_effect=unlocked))

    def check_unlocked(self):
        with (config.RUNS / ".slots.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def queued(self, name, clock, **extra):
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "log.txt").write_text("launch\n", encoding="utf-8")
        history.start_run(name, repo="acme", started_at=clock.wall)
        record.save_state(directory, {"run_id": name, "state": "queued", "slot_waiting": True,
                                      "queued_at": clock.wall, "run_depth": 0, **record.process_owner(), **extra})
        return directory

    def finish(self, *directories):
        for directory in directories:
            record.save_state(directory, {**record.read_state(directory), "state": "pass", "slot_waiting": False})

    def wait_kinds(self, run_id):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT started_at, ended_at, wait_kind FROM phases "
                              "WHERE run_id=? AND phase='slot wait' ORDER BY started_at", (run_id,)).fetchall()

    def run_wait(self, directory, clock, readings, *, idle=None, between=..., validate=None, done=True,
                 load=lambda _: 0.0):
        polls, pickups, idles = [], [], []
        self.memory.reset_mock()
        self.looks = []     # when the cheap load was read; it reads calm unless a test says otherwise
        self.probes, placement = [], None

        def sample(*_, memory_only=False, **modes):
            nonlocal placement
            if memory_only:
                self.check_unlocked()
                self.assertTrue(modes.get("shared_memory"))
                self.assertEqual(modes.get("units"), placement)
                self.probes.append(clock.mono - START)
            else:
                placement = modes.get("units")
                polls.append(clock.mono - START)
            return readings(clock) if callable(readings) else readings

        cb = (lambda b: pickups.append((clock.mono - START, b))) if between is ... else between
        with patch.object(gate, "time", clock), patch.object(history, "time", clock), \
                patch.object(host, "time", clock), \
                patch.object(host, "host_readings", side_effect=sample), \
                patch.object(os, "getloadavg", side_effect=lambda: (
                    self.looks.append(clock.mono - START), (load(clock), 0.0, 0.0))[1]), \
                patch.object(host, "idle_reading", side_effect=lambda: (
                    idles.append(clock.mono - START), idle(clock, len(idles)) if callable(idle) else clock.reading())[1]):
            state = gate.wait_for_slot(directory, between=cb, validate=validate)
        done and self.finish(directory)
        return state, polls, pickups, idles

    def test_small_and_large_host_threshold_and_early_wake(self):
        for tag, base, below, exact in (("small", SMALL, 119, 120), ("large", LARGE, 3839, 3840)):
            with self.subTest(host=tag):
                clock = FakeClock(lambda c, s, b=below, e=exact: c.advance(s, idle_ticks=b if len(c.sleeps) == 1 else e))
                run_dir = self.queued(f"wake-{tag}", clock)
                before_keys = set(record.read_state(run_dir))
                state, polls, pickups, idles = self.run_wait(
                    run_dir, clock, lambda c, r=base: {**r, "building_cpu_used": 1, "building_cpu_waited": 3} if c.mono < START + 12.0 else r, done=False)
                self.assertEqual((state["state"], clock.sleeps, polls, pickups, idles,
                                  history.get(run_dir.name)["slot_wait_seconds"], self.wait_kinds(run_dir.name)),
                                 ("running", [6.0, 6.0], [0.0, 12.0], [(12.0, None)], [0.0, 6.0, 12.0], 12.0, [(START, START + 12.0, "cpu")]))
                self.assertTrue((run_dir / "log.txt").read_text().startswith("waited 0 min for a slot (cpu)\n"))
                self.assertEqual(set(json.loads((config.RUNS / ".slots.queue").read_text())), {"at", "running", "queue", "since", "took", "last_in", "turns"})
                self.assertEqual(set(record.read_state(run_dir)) - before_keys, {"slot_waited", "slot_started_at"})
                self.finish(run_dir)

    def test_false_positive_slow_refusal_and_pickup_keep_original_deadline(self):
        clock = FakeClock()
        _, polls, pickups, idles = self.run_wait(self.queued("false-pos", clock), clock, lambda c: STARVED if c.mono < START + 36.0 else HOST)
        self.assertEqual((clock.sleeps, polls, pickups, idles, history.get("false-pos")["slot_wait_seconds"], self.wait_kinds("false-pos")),
                         ([6.0, 24.0, 6.0], [0.0, 6.0, 30.0, 36.0], [(6.0, None), (30.0, None), (36.0, None)], [0.0, 6.0, 30.0, 36.0], 36.0, [(START, START + 36.0, "cpu")]))
        clock = FakeClock()
        _, polls, _, _ = self.run_wait(self.queued("slow-refusal", clock), clock, lambda c: (
            (now := c.mono - START) == 6.0 and c.advance(26.0, idle_ticks=26 * TICKS * 4), STARVED if now < 30.0 else HOST)[1])
        self.assertEqual((clock.sleeps, polls, history.get("slow-refusal")["slot_wait_seconds"]), ([6.0], [0.0, 6.0, 32.0], 32.0))
        # A pickup after a full poll, with no wake to carry, still keeps the wait it takes.
        for tag, ret_val, delay, idle, at, sleeps, polled in (
                ("launch", None, 0.0, 4, 6.0, [6.0, 24.0], [0.0, 6.0, 30.0]),
                ("resume", lambda _s: None, 5.0, 4, 6.0, [6.0, 19.0], [0.0, 11.0, 30.0]),
                ("no-wake", None, 5.0, 0.4, 30.0, [6.0] * 5, [0.0, 35.0])):
            with self.subTest(pickup=tag):
                clock, picked, polls = FakeClock(lambda c, s, i=idle: c.advance(s, idle_ticks=int(s * TICKS * i))), [], []
                up_dir = self.queued(f"pickup-{tag}", clock)
                pickup = lambda cnt, d=delay: (not picked) and (picked.append(clock.mono - START), d and clock.advance(d, idle_ticks=int(d * TICKS * 4)),
                    run.pickup_while_queued(up_dir, cnt, execv=lambda *_: (_ for _ in ()).throw(EOFError), current="new"))
                with patch.object(gate, "time", clock), patch.object(history, "time", clock), \
                        patch.object(host, "idle_reading", side_effect=clock.reading), \
                        patch.object(host, "host_readings", side_effect=lambda *_, **__: (polls.append(clock.mono - START), STARVED if clock.mono < START + 30.0 else HOST)[1]), \
                        patch.object(run, "_PICKUP_START", "old"), patch.dict(os.environ, {config.RUN_DIR_ENV: str(up_dir)}), \
                        patch.object(sys, "argv", ["ak", "run", "task.md", "--bg"]):
                    with self.assertRaises(EOFError):
                        gate.wait_for_slot(up_dir, between=pickup)
                    state = gate.wait_for_slot(up_dir, between=lambda _: None, validate=ret_val)
                self.assertEqual((state["state"], picked, clock.sleeps, polls, history.get(up_dir.name)["slot_wait_seconds"],
                                  self.wait_kinds(up_dir.name), gate._CPU_RETRY_ENV in os.environ),
                                 ("running", [at], sleeps, polled, polled[-1], [(START, START + polled[-1], "cpu")], False))
                self.finish(up_dir)

    def test_memory_falling_continuous_pressure_ownership_and_promotion(self):
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * SMALL["cpus"])))
        run_dir = self.queued("mem-fall", clock)
        _, polls, _, idles = self.run_wait(run_dir, clock, lambda c: {**SMALL, "building_cpu_used": 1, "building_cpu_waited": 3}
            if c.mono == START else ({**SMALL, "free_mb": 256.0} if c.mono < START + 60.0 else SMALL))
        self.assertEqual((clock.sleeps[:2], polls, idles, history.get("mem-fall")["slot_wait_seconds"], self.wait_kinds("mem-fall")),
                         ([6.0, 24.0], [0.0, 6.0, 30.0, 60.0], [0.0, 6.0], 60.0, [(START, START + 6.0, "cpu"), (START + 6.0, START + 60.0, "memory")]))
        self.assertTrue((run_dir / "log.txt").read_text().startswith("waited 1 min for a slot (memory)\n"))
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 0.4)))
        _, polls, pickups, idles = self.run_wait(self.queued("cont-cpu", clock), clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
        self.assertEqual((clock.sleeps, polls, pickups, idles, history.get("cont-cpu")["slot_wait_seconds"]),
                         ([6.0] * 5, [0.0, 30.0], [(30.0, None)], [0.0, 6.0, 12.0, 18.0, 24.0], 30.0))
        for tag, change in (("stopped", {"state": "stopped", "slot_waiting": False}), ("replaced", {"pid": os.getpid() + 99})):
            with self.subTest(owner=tag):
                clock = FakeClock(lambda c, s, ch=change: (FAST(c, s), record.save_state(run_dir, {**record.read_state(run_dir), **ch})))
                run_dir = self.queued(f"own-{tag}", clock)
                with self.assertRaises(record.StopRequested):
                    self.run_wait(run_dir, clock, lambda c: STARVED if c.mono == START else HOST, done=False)
                self.assertEqual((clock.sleeps, history.get(run_dir.name)["slot_wait_seconds"]), ([6.0], 6.0))
                self.assertLessEqual(change.items(), record.read_state(run_dir).items())
        clock = FakeClock(lambda c, s: (FAST(c, s), len(c.sleeps) == 1 and (
            self.finish(ahead), (config.RUNS / ".slots.queue").write_text(json.dumps({"at": c.wall, "queue": ["behind-run"]})))))
        ahead, run_dir = self.queued("ahead-run", clock, queued_at=START - 10.0), self.queued("behind-run", clock)
        _, polls, _, idles = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 36.0 else HOST)
        self.assertEqual((clock.sleeps, polls, idles, history.get("behind-run")["slot_wait_seconds"]), ([30.0, 6.0], [30.0, 36.0], [30.0, 36.0], 36.0))
        handed, clock = [], FakeClock(lambda c, s: (FAST(c, s), (config.RUNS / ".slots.queue").write_text(json.dumps({"at": c.wall, "queue": ["first-run", "demoted"]}))))
        run_dir = self.queued("demoted", clock)
        with self.assertRaises(StopIteration):
            self.run_wait(run_dir, clock, STARVED, between=lambda cnt: (handed.append((clock.mono - START, cnt)), (_ for _ in ()).throw(StopIteration)), done=False)
        self.assertEqual((clock.sleeps, handed, record.read_state(run_dir)["state"]), ([6.0], [(6.0, (START, START + 6.0))], "queued"))

    def test_ordinary_timing_and_damaged_readings(self):
        for name, env, hold, extra, between, validate, holder, steady in (
            ("load-injected", {"AK_MAX_LOAD": "4", "AK_HOST_READINGS": "{}"}, LOADED, {}, ..., None, False, False),
            ("load-frozen", {"AK_MAX_LOAD": "4"}, {**HOST, "load": 4.0}, {}, ..., None, True, False),
            ("load-no-between", {"AK_MAX_LOAD": "4"}, LOADED, {}, None, None, False, False),
            ("load-validate", {"AK_MAX_LOAD": "4"}, LOADED, {}, ..., lambda _s: None, False, False),
            ("load-and-memory", {"AK_MAX_LOAD": "4"}, {**LOADED, "free_mb": 256.0}, {}, ..., None, False, False),
            ("stale-load", {"AK_MAX_LOAD": "4"}, HOST, {"slot_wait_kind": "load", "slot_wait_reason": "waiting for the host to calm"}, ..., None, False, True),
            ("memory", {}, {**SMALL, "free_mb": 256.0}, {}, ..., None, False, False),
            ("memory-injected", {"AK_HOST_READINGS": "{}"}, {**SMALL, "free_mb": 256.0}, {}, ..., None, False, False),
            ("unit-mem", {}, {**HOST, "unit_memory_current_mb": 950.0, "unit_memory_high_mb": 1000.0}, {}, ..., None, False, False),
            ("stale-cpu", {}, HOST, {"slot_wait_kind": "cpu", "slot_wait_reason": "waiting for the runs' CPU"}, ..., None, False, True),
            ("no-between", {}, STARVED, {}, None, None, False, False),
            ("validate", {}, STARVED, {}, ..., lambda _s: None, False, False),
            ("bad-cpus", {}, {**STARVED, "cpus": 0}, {}, ..., None, False, False),
        ):
            with self.subTest(case=name), patch.dict(os.environ, env):
                holder_dir = None
                clock = FakeClock(lambda c, s: (FAST(c, s), holder_dir and self.finish(holder_dir)))
                if holder:
                    holder_dir = self.queued(f"hold-{name}", clock, state="running", slot_waiting=False)
                if steady:
                    (config.RUNS / ".slots.queue").write_text(json.dumps({"at": clock.wall, "running": 0, "queue": [], "since": 0, "took": [], "last_in": clock.wall, "turns": []}))
                with patch.object(history, "recent_peak_rss_mb", return_value=None if steady else 200.0), \
                        patch.object(host, "frozen_cgroup", return_value=name == "load-frozen"):
                    _, polls, _, idles = self.run_wait(self.queued(f"ord-{name}", clock, **extra), clock,
                                                       lambda c, h=hold: h if c.mono == START else HOST, between=between, validate=validate)
                self.assertEqual((polls, idles, self.looks), ([0.0, 30.0], [], []))
                if name not in ("memory", "load-and-memory"):
                    self.assertEqual(clock.sleeps, [30.0])
                    self.memory.assert_not_called()
        for name, reader, expected in (
            ("missing-before", lambda c, n: None, [30.0]),
            ("missing-after", lambda c, n: c.reading() if n == 1 else None, [6.0, 24.0]),
            ("changed-rate", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks, TICKS if n == 1 else 250), [6.0, 24.0]),
            ("reset-ticks", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks if n == 1 else 0, TICKS), [6.0, 24.0]),
            ("backward-boot", lambda c, n: host.IdleReading(c.boot_ns if n == 1 else c.boot_ns - 10**10, c.idle_ticks, TICKS), [6.0, 24.0]),
            ("same-boot", lambda c, n: host.IdleReading(BOOT, c.idle_ticks, TICKS), [6.0, 24.0]),
            ("tiny-boot", lambda c, n: host.IdleReading(BOOT + (0 if n == 1 else 10**6), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("suspend-40ms", lambda c, n: host.IdleReading(c.boot_ns + (0 if n == 1 else 40_000_000), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("suspend-12s", lambda c, n: host.IdleReading(c.boot_ns + (0 if n == 1 else 12 * 10**9), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("jumped-boot", lambda c, n: host.IdleReading(BOOT + (0 if n == 1 else 60 * 10**9), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("impossible-idle", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks + (0 if n == 1 else 6 * TICKS * 9), TICKS), [6.0, 24.0]),
            ("bad-reading", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks, 0), [30.0]),
        ):
            with self.subTest(case=name):
                clock = FakeClock()
                _, polls, _, _ = self.run_wait(self.queued(f"dmg-{name}", clock), clock, lambda c: STARVED if c.mono < START + 30.0 else HOST, idle=reader)
                self.assertEqual((clock.sleeps, polls, history.get(f"dmg-{name}")["slot_wait_seconds"]), (expected, [0.0, 30.0], 30.0))
        for shift in (-60.0, 60.0):
            with self.subTest(wall_shift=shift):
                clock = FakeClock(lambda c, s, d=shift: (c.advance(s), setattr(c, "wall", c.wall + d)))
                _, polls, _, _ = self.run_wait(self.queued(f"wall-{int(shift)}", clock), clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
                self.assertEqual((clock.sleeps, polls), ([6.0] * 5, [0.0, 30.0]))
        clock = FakeClock(lambda c, s: c.advance(35.0, idle_ticks=35 * TICKS * 4))
        _, polls, _, idles = self.run_wait(self.queued("oversleep", clock), clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
        self.assertEqual((clock.sleeps, polls, idles, history.get("oversleep")["slot_wait_seconds"]), ([6.0], [0.0, 35.0], [0.0], 35.0))
        for tag, extra_ticks, expected_polls in (("valid-floor", 1201, [0.0, 6.004]), ("over-floor", 1202, [0.0, 30.004])):
            with self.subTest(rounding=tag):
                clock = FakeClock(lambda c, s, t=extra_ticks: c.advance(s + 0.004, idle_ticks=t))
                _, polls, _, _ = self.run_wait(self.queued(f"round-{tag}", clock), clock, lambda c: {**SMALL, "building_cpu_used": 1, "building_cpu_waited": 3} if c.mono == START else SMALL)
                self.assertEqual([round(p, 3) for p in polls], expected_polls)

    def load_wait(self, name, calm_at, *, load=None, readings=None, on_sleep=FAST, **kw):
        """A wait under a pinned maximum of 4, its load 10 until `calm_at` and exactly 4 from then."""
        clock = FakeClock(on_sleep)
        level = lambda c: 10.0 if c.mono < START + calm_at else 4.0
        with patch.dict(os.environ, {"AK_MAX_LOAD": "4"}):
            _, polls, pickups, idles = self.run_wait(
                self.queued(name, clock), clock, readings or (lambda c: {**HOST, "load": level(c)}),
                load=load or level, **kw)
        self.assertEqual(idles, [])
        return clock, polls, pickups

    def test_a_real_load_wait_rechecks_on_relief(self):
        clock, polls, pickups = self.load_wait("relief", 7.0)
        self.assertEqual((clock.sleeps, self.looks, polls, pickups),
                         ([6.0, 6.0], [6.0, 12.0], [0.0, 12.0], [(12.0, None)]))
        self.assertEqual(history.get("relief")["slot_wait_seconds"], 12.0)
        self.assertEqual(self.wait_kinds("relief"), [(START, START + 12.0, "load")])
        for poll in (0.5, 3.0, 30.0, 125.0):
            for part in (0.05, 0.3, 0.5, 0.75, 0.95, 1.3):
                with self.subTest(poll=poll, part=part), patch.object(gate, "SLOT_POLL", poll):
                    _, polls, _ = self.load_wait(f"scale-{poll}-{part}", poll * part)
                    self.assertLessEqual(polls[-1] - poll * part, poll / 5 + 1e-6)
                    # Nothing is fully read again before the relief, but at each poll's end.
                    self.assertEqual(len(polls), 2 if part < 1 else 3)

    def test_a_steady_or_unread_load_waits_the_full_poll(self):
        def unread(_clock):
            raise OSError("no load average")

        for name, load, sleeps in (("steady", lambda _: 10.0, [6.0] * 5),
                                   ("just-over", lambda _: 4.01, [6.0] * 5),
                                   ("unread", unread, [6.0, 24.0]),
                                   ("nan", lambda _: float("nan"), [6.0, 24.0]),
                                   ("infinite", lambda _: float("-inf"), [6.0, 24.0]),
                                   ("negative", lambda _: -1.0, [6.0, 24.0])):
            with self.subTest(load=name):
                clock, polls, _ = self.load_wait(f"full-{name}", 30.0, load=load)
                self.assertEqual((clock.sleeps, polls), (sleeps, [0.0, 30.0]))
        clock, polls, _ = self.load_wait("zero", 6.0, load=lambda _: 0.0)
        self.assertEqual((clock.sleeps, polls), ([6.0], [0.0, 6.0]))
        # Past the deadline, in its sleep or in the look itself, the full poll decides.
        clock, polls, _ = self.load_wait("overslept", 30.0, on_sleep=lambda c, _s: c.advance(35.0))
        self.assertEqual((clock.sleeps, self.looks, polls), ([6.0], [], [0.0, 35.0]))
        clock, polls, _ = self.load_wait("slow-look", 30.0, load=lambda c: (c.advance(26.0), 0.0)[1])
        self.assertEqual((clock.sleeps, self.looks, polls), ([6.0], [6.0], [0.0, 32.0]))

    def test_a_load_wake_grants_nothing_and_keeps_the_deadline(self):
        clock, polls, _ = self.load_wait("false-calm", 36.0, load=lambda _: 0.0)
        self.assertEqual((clock.sleeps, self.looks, polls),
                         ([6.0, 24.0, 6.0], [6.0, 36.0], [0.0, 6.0, 30.0, 36.0]))
        self.assertEqual(self.wait_kinds("false-calm"), [(START, START + 36.0, "load")])

        scarce = lambda c: (LOADED if c.mono == START else
                            {**HOST, "free_mb": 256.0} if c.mono < START + 60.0 else HOST)
        clock, polls, _ = self.load_wait("scarce", 6.0, readings=scarce)
        self.assertEqual((clock.sleeps[:2], polls), ([6.0, 24.0], [0.0, 6.0, 30.0, 60.0]))
        self.assertEqual(self.wait_kinds("scarce"), [(START, START + 6.0, "load"),
                                                     (START + 6.0, START + 60.0, "memory")])

        # A pickup's exec carries the deadline: the new process gets no early attempt of its own.
        clock, directory = FakeClock(), self.queued("picked", FakeClock())
        busy = lambda c: LOADED if c.mono < START + 30.0 else HOST
        with patch.dict(os.environ, {"AK_MAX_LOAD": "4"}):
            with self.assertRaises(EOFError):
                self.run_wait(directory, clock, busy, done=False,
                              between=lambda _: (_ for _ in ()).throw(EOFError))
            _, polls, _, _ = self.run_wait(directory, clock, busy)
        self.assertEqual((clock.sleeps, self.looks, polls), ([6.0, 24.0], [], [6.0, 30.0]))
        self.assertEqual(self.wait_kinds("picked"), [(START, START + 30.0, "load")])

    def test_a_load_wake_that_lost_its_launch_or_place_claims_nothing(self):
        for tag, change in (("stopped", {"state": "stopped", "slot_waiting": False}),
                            ("replaced", {"pid": os.getpid() + 99})):
            with self.subTest(owner=tag):
                directory = config.RUNS / f"load-{tag}"

                def taken(clock, seconds):
                    clock.advance(seconds)
                    record.save_state(directory, {**record.read_state(directory), **change})

                with self.assertRaises(record.StopRequested):
                    self.load_wait(directory.name, 6.0, on_sleep=taken, done=False)
                self.assertEqual(self.looks, [6.0])
                self.assertEqual(history.get(directory.name)["slot_wait_seconds"], 6.0)
                self.assertLessEqual(change.items(), record.read_state(directory).items())

        def demoted(clock, seconds):
            clock.advance(seconds)
            queue = ["other", "load-demoted"] if clock.mono < START + 30.0 else ["load-demoted"]
            (config.RUNS / ".slots.queue").write_text(json.dumps({"at": clock.wall, "queue": queue}))

        clock, polls, pickups = self.load_wait("load-demoted", 6.0, on_sleep=demoted)
        self.assertEqual((clock.sleeps, self.looks, polls), ([6.0, 24.0], [6.0], [0.0, 30.0]))
        self.assertEqual(pickups, [(6.0, (START, START + 6.0)), (30.0, None)])

    def waiter_trip(self, tag, busy, seen):
        """Full checks' times where an early wake at 6 s of a 30 s poll meets another run first in
        line until 12 s, `seen` before the wake's pickup or during it, on real execs' arguments."""
        def exec_(_, argv):
            raise EOFError(argv)

        def step(clock, seconds):
            before, _ = clock.mono - START, FAST(clock, seconds)
            if seen == "before" and before < 6.0 <= clock.mono - START:
                overtake()
            if before < 12.0 <= clock.mono - START:
                self.finish(config.RUNS / f"{tag}-peer")
                gate._save_queue(0, [tag])

        def overtake():
            peer = self.queued(f"{tag}-peer", clock, first=True)
            gate._save_queue(0, [peer.name, tag])

        def pickup(cursor):
            moved = seen == "during" and cursor is None and clock.mono == START + 6.0
            moved and overtake()
            run.pickup_while_queued(directory, cursor, execv=exec_, current="new" if moved else "old")

        clock, polls = FakeClock(step), []
        directory = self.queued(tag, clock)
        with patch.object(waiter, "time", clock), patch.object(os, "execv", exec_), \
                patch.object(run, "_PICKUP_START", "old"), patch.object(waiter, "head", return_value="old"), \
                patch.object(sys, "argv", ["ak", "run", "task.md"]), \
                patch.dict(os.environ, {"AK_MAX_LOAD": "4", config.RUN_DIR_ENV: str(directory)}):
            while record.read_state(directory)["state"] == "queued":
                try:
                    self.run_wait(directory, clock, lambda c: (
                        polls.append(c.mono - START), HOST if c.mono >= START + 30.0 else
                        busy(c) if callable(busy) else busy)[1], between=pickup)
                except EOFError as replaced:
                    if waiter.__file__ in (argv := replaced.args[0]):
                        with self.assertRaises(EOFError):
                            waiter.main(argv[4:])
        self.assertNotIn(gate._CPU_RETRY_ENV, os.environ)
        self.assertEqual(history.get(tag)["slot_wait_seconds"], polls[-1])
        return polls

    def test_a_wake_keeps_its_deadline_through_the_waiter(self):
        self.meminfo.write_text("MemAvailable: 1024000 kB\n")
        for kind, busy in (("load", LOADED), ("cpu", STARVED), ("free", {**AMPLE, "free_mb": 990})):
            for seen in ("before", "during"):
                with self.subTest(kind=kind, seen=seen):
                    self.assertEqual(self.waiter_trip(f"{kind}-{seen}", busy, seen), [0.0, 12.0, 30.0])
        for seen in ("before", "during"):
            with self.subTest(kind="memory", seen=seen):
                holders = self.growing(f"memory-{seen}", (6,))
                self.assertEqual(self.waiter_trip(f"memory-{seen}", lambda c: (
                    SHORT if c.mono == START else {**SHORT, "free_mb": 900}), seen), [0.0, 12.0, 30.0])
                self.finish(*holders)

    def growing(self, tag, ends, *, went_in=START - 900, peak=None):
        """Runs holding a slot since `went_in`, `peak` MiB their most so far, whose last launch ages
        out of its reservation each of `ends` seconds from START; None launched nothing."""
        holders = [self.queued(f"{tag}-holds-{at}", FakeClock(), state="running", slot_waiting=False,
                               slot_started_at=went_in) for at in range(len(ends))]
        for holder, end in zip(holders, ends):
            end is None or self.launch(holder, end)
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("UPDATE runs SET peak_rss_mb=? WHERE run_id=?", (peak, holder.name))
        return holders

    def launch(self, holder, end):
        (holder / worker.LAUNCHED).touch()
        os.utime(holder / worker.LAUNCHED, (START + end - gate.STARTING,) * 2)

    def memory_wait(self, name, readings, ends=(6, 14), *, on_sleep=FAST, holds={}, until=30.0, scope=None, **kw):
        """A wait while runs hold growth until each of `ends`, on `readings` before `until` and with
        room for everything from then: (its sleeps, its polls)."""
        clock, holders = FakeClock(on_sleep), self.growing(name, ends, **holds)
        try:
            _, polls, self.pickups, idles = self.run_wait(self.queued(name, clock, scope=scope), clock, lambda c: (
                ROOMY if c.mono >= START + until else readings(c) if callable(readings) else readings), **kw)
        finally:
            self.finish(*holders)
        self.assertEqual((idles, self.looks), ([], []))     # it samples no CPU and no load
        self.assertEqual(history.get(name)["slot_wait_seconds"], polls[-1])
        return clock.sleeps, polls

    def test_recovered_group_memory_rechecks_a_waiting_launch(self):
        for tag, ends, levels, scope in (("one", (), (199, 200), None),
                                        ("overlap", (60, 90), (559, 599, 600), "acme")):
            name = f"group-{tag}"
            with self.subTest(case=name), patch.object(history, "recent_peak_rss_mb", return_value=200) as peak:
                def readings(clock):
                    room = levels[min(len(clock.sleeps), len(levels) - 1)]
                    return {**AMPLE, "memory_groups": [("/acme.slice", room, 3000)]}

                _, polls = self.memory_wait(name, readings, ends, scope=scope)
                at = 6 * (len(levels) - 1)
                self.assertEqual(polls, [0, at])
                self.assertEqual(self.probes, list(range(6, at + 1, 6)))
                self.assertEqual(peak.call_count, 2)
                self.assertEqual(self.wait_kinds(name), [(START, START + at, "unit memory")])
                self.memory.assert_not_called()

    def test_group_wake_distinguishes_zero_swap_from_an_unread_counter(self):
        runs = gate.orch.run_slice_cgroup()
        runs.mkdir()
        swap = runs / "memory.swap.current"

        def readings(clock):
            room = before if clock.mono == START else 200
            return {**UNIT, "slice_memory_used_mb": 3000 - room, "runs_memory_swap_mb": host._swap_mb(runs),
                    "memory_groups": [("/acme.slice", room, 3000)]}

        def step(clock, seconds):
            FAST(clock, seconds)
            if tag == "missing" and clock.mono == START + 6:
                swap.unlink()
            else:
                swap.write_text("0")

        # A run can be 1 MiB short on RAM alone or after charging swap above the allowance.
        for before, initial in ((199, 0), (200, 751)):
            for tag, at in (("missing", 30), ("zero", 6)):
                with self.subTest(case=tag, initial=initial):
                    swap.write_text(str(initial << 20))
                    _, polls = self.memory_wait(f"group-swap-{tag}-{initial}", readings, (), on_sleep=step)
                    self.assertEqual((self.probes, polls), ([6], [0, at]))

    def test_group_memory_is_only_a_hint(self):
        high, cap = ("/acme.slice", 199, 3000), ("/acme.slice", 1199, 4000)
        short = {**AMPLE, "memory_groups": [high, cap]}
        ready = {**AMPLE, "memory_groups": [("/acme.slice", 200, 3000), cap]}
        for tag, change in (("lost", {"memory_groups": [cap]}),
                            ("moved", {"memory_groups": [("/other.slice", 200, 3000), cap]}),
                            ("unknown", {"memory_groups": [("/acme.slice", None, 3000), cap]}),
                            ("impossible", {"memory_groups": [("/acme.slice", 3001, 3000), cap]}),
                            ("pressure", {"slice_memory_pressure": None}), ("ram", {"free_mb": float("nan")})):
            with self.subTest(case=tag):
                def sample(clock):
                    if clock.mono == START:
                        return short
                    return {**ready, **change} if clock.mono == START + 6 else ready

                _, polls = self.memory_wait(f"group-{tag}", sample, ())
                self.assertEqual((self.probes, polls), ([6], [0, 30]))

        for tag, after in (("busy", short), ("stalls", {**ready, "slice_memory_pressure": 15}),
                           ("swap", {**ready, "slice_memory_used_mb": 2800, "slice_memory_high_mb": 3000,
                                     "runs_memory_swap_mb": 751})):
            with self.subTest(case=tag):
                _, polls = self.memory_wait(f"group-{tag}", lambda c: short if c.mono == START else after, ())
                self.assertEqual((self.probes, polls), ([6, 12, 18, 24], [0, 30]))

        def reserve(clock):
            return short if clock.mono == START else {
                **AMPLE, "memory_groups": [("/acme.slice", 600, 3000), cap], "free_mb": 1599}

        _, polls = self.memory_wait("group-reserve", reserve, (60, 90))
        self.assertEqual((self.probes, polls), ([6, 12, 18, 24], [0, 30]))

        with patch.dict(os.environ, {"AK_HOST_READINGS": "{}"}):
            self.assertEqual(self.memory_wait("group-injected", short, ()), ([30], [0, 30]))
            self.assertEqual(self.probes, [])

        def promoted(clock, seconds):
            FAST(clock, seconds)
            gate._save_queue(0, ["group-demoted"])

        with patch.object(gate.handback, "redress_seat",
                          side_effect=lambda _: gate._save_queue(0, ["other", "group-demoted"])):
            self.assertEqual(self.memory_wait("group-demoted", short, (), on_sleep=promoted), ([30], [0, 30]))
            self.assertEqual(self.probes, [])

        _, polls = self.memory_wait("group-cpu", lambda c: short if c.mono == START else {**ready, **STARVED}, ())
        self.assertEqual((self.probes, polls), ([6], [0, 6, 30]))
        self.assertEqual(self.wait_kinds("group-cpu"), [
            (START, START + 6, "unit memory"), (START + 6, START + 30, "cpu")])

    def test_recovered_free_memory_rechecks_a_waiting_launch(self):
        for cpus, scale in ((2, 1), (32, 16)):
            for tag, price, ends, levels in (
                    ("reserve", 200, (), (990, 1000)),
                    ("peak", 1200, (), (1050, 1199, 1200)),
                    ("overlap", 200, (60, 90), (1250, 1599, 1600)),
                    ("above-reserve", 200, (60, 90), (1500, 1600))):
                name = f"free-{tag}-{cpus}"
                with self.subTest(case=name), patch.object(
                        history, "recent_peak_rss_mb", return_value=price * scale) as peak:
                    def available(clock):
                        return levels[min(len(clock.sleeps), len(levels) - 1)] * scale

                    def step(clock, seconds):
                        FAST(clock, seconds)
                        self.meminfo.write_text(f"MemAvailable: {available(clock) * 1024} kB\n")

                    def readings(clock):
                        return {**AMPLE, "cpus": cpus, "mem_total_mb": 5000 * scale, "free_mb": available(clock)}

                    _, polls = self.memory_wait(name, readings, ends, on_sleep=step)
                    at = 6 * (len(levels) - 1)
                    self.assertEqual(polls, [0, at])
                    self.assertEqual(peak.call_count, 2)
                    self.assertEqual(self.memory.call_count, len(levels) - 1)
                    self.assertEqual(self.pickups, [(at, None)])
                    self.assertEqual(self.wait_kinds(name), [(START, START + at, "memory")])

    def test_free_memory_is_only_a_hint(self):
        low = {**AMPLE, "free_mb": 990}
        self.meminfo.write_text("MemAvailable: 1024000 kB\n")
        with patch.object(history, "recent_peak_rss_mb", return_value=None):
            self.assertEqual(self.memory_wait("free-unmeasured", low, (), until=6)[1], [0, 6])
        for tag, kb in (("missing", None), ("low", 1023999), ("negative", -1), ("bad", "bad"),
                        ("nan", "nan"), ("infinite", "inf")):
            with self.subTest(case=tag):
                self.meminfo.write_text("" if kb is None else f"MemAvailable: {kb} kB\n")
                _, polls = self.memory_wait(f"free-{tag}", low, ())
                self.assertEqual(polls, [0, 30])
        self.meminfo.write_text("MemAvailable: 1024000 kB\n")
        _, polls = self.memory_wait("free-cpu", lambda c: low if c.mono == START else STARVED, ())
        self.assertEqual(polls, [0, 6, 30])
        self.memory.assert_called_once_with("MemAvailable")
        self.assertEqual(self.wait_kinds("free-cpu"), [
            (START, START + 6, "memory"), (START + 6, START + 30, "cpu")])

    def test_expiring_reservations_recheck_the_whole_start(self):
        for cpus, scale in ((2, 1), (32, 16)):
            sized = lambda r: {key: value * scale if key.endswith("_mb") else value for key, value in r.items()}
            for gate_, kind, short in (
                    ("host", "memory", SHORT), ("unit", "unit memory", UNIT),
                    ("group", "unit memory", {**AMPLE, "memory_groups": [["/acme.slice", 250 * scale, 3000 * scale]]})):
                short, name = {**sized(short), "cpus": cpus}, f"{gate_}-{cpus}"
                with self.subTest(gate=gate_, cpus=cpus), \
                        patch.object(history, "recent_peak_rss_mb", return_value=200.0 * scale), \
                        patch.object(gate, "_shows_nothing_yet", wraps=gate._shows_nothing_yet) as aged:
                    self.assertEqual(self.memory_wait(name, short), ([14.0], [0.0, 14.0]))
                    self.assertEqual(aged.call_count, 4)    # each holder's stamp, once a poll
                    self.assertEqual(self.pickups, [(14.0, None)])
                    self.assertEqual(self.wait_kinds(name), [(START, START + 14.0, kind)])

                    # Launched again meanwhile, to age out before the poll ends: no second early look.
                    again = lambda c, s: (FAST(c, s), self.launch(config.RUNS / f"{name}-again-holds-1", 20))
                    self.assertEqual(self.memory_wait(f"{name}-again", short, on_sleep=again),
                                     ([14.0, 16.0], [0.0, 14.0, 30.0]))
                    self.assertEqual(self.wait_kinds(f"{name}-again"), [(START, START + 30.0, kind)])

                    starved = lambda c: short if c.mono == START else {
                        **short, "building_cpu_used": 1, "building_cpu_waited": 4}
                    self.assertEqual(self.memory_wait(f"{name}-cpu", starved), ([14.0, 16.0], [0.0, 14.0, 30.0]))
                    self.assertEqual(self.wait_kinds(f"{name}-cpu"), [
                        (START, START + 14.0, kind), (START + 14.0, START + 30.0, "cpu")])

    def test_memory_no_expiry_clears_waits_the_full_poll(self):
        self.meminfo.write_text("MemAvailable: 921600 kB\n")
        # With no peak measured nothing is reserved, so nothing expires; the first poll admits where
        # there is room and only spaces the next start from it.
        with patch.object(history, "recent_peak_rss_mb", return_value=None):
            self.assertEqual(self.memory_wait("unmeasured-short", {**UNIT, "free_mb": 1250}), ([30.0], [0.0, 30.0]))
            self.memory.assert_not_called()
            self.assertEqual(self.memory_wait("unmeasured", ROOMY), ([], [0.0]))
            self.assertEqual(self.memory_wait("spaced", ROOMY), ([30.0], [0.0, 30.0]))
        for name, readings, ends, kw in (
                ("later", SHORT, (6, 30), {}),
                ("inadequate", {**SHORT, "free_mb": 999}, (6, 14), {}),
                ("another-gate", {**UNIT, "free_mb": 1250, "slice_memory_used_mb": 2801}, (6, 14), {}),
                ("stale", SHORT, (6, 14), {"holds": {"went_in": START - 100}}),
                ("future", SHORT, (6, 200), {}),
                ("missing", SHORT, (6, None), {}),
                ("measured", {**UNIT, "slice_memory_used_mb": 2801}, (6, 14), {"holds": {"peak": 200}}),
                ("pressure", {**SHORT, "slice_memory_pressure": 15}, (6, 14), {}),
                ("swap", {**SHORT, "slice_memory_used_mb": 2000, "slice_memory_high_mb": 3000,
                          "runs_memory_swap_mb": 1600}, (6, 14), {}),
                ("no-between", SHORT, (6, 14), {"between": None}),
                ("validate", SHORT, (6, 14), {"validate": lambda _: None})):
            with self.subTest(case=name):
                sleeps, polls = self.memory_wait(name, readings, ends, **kw)
                self.assertEqual(polls, [0.0, 30.0])
                if name in ("measured", "no-between", "validate"):
                    self.assertEqual(sleeps, [30.0])
                    self.memory.assert_not_called()

    def test_a_memory_wake_keeps_its_clocks_its_deadline_and_its_owner(self):
        # A launch ages by the wall clock, which may lag the sleep or be set back during it.
        slew = lambda c, s: (FAST(c, s), len(c.sleeps) == 1 and setattr(c, "wall", c.wall - 0.25))
        self.assertEqual(self.memory_wait("slew", SHORT, on_sleep=slew), ([14.0, 0.25], [0.0, 14.25]))
        back = lambda c, s: (FAST(c, s), setattr(c, "wall", c.wall - 60.0))
        self.assertEqual(self.memory_wait("set-back", SHORT, on_sleep=back), ([14.0, 16.0], [0.0, 30.0]))
        # Past the poll's end it is that poll, so a refusal then waits a whole one.
        late = lambda c, s: FAST(c, 35.0 if len(c.sleeps) == 1 else s)
        self.assertEqual(self.memory_wait("overslept", lambda c: SHORT if c.mono == START else {
            **SHORT, "free_mb": 900}, on_sleep=late, until=60.0)[1], [0.0, 35.0, 65.0])

        # A pickup's exec carries the deadline, though the growth it meets ages out before that.
        clock, holders = FakeClock(), self.growing("picked", (6, 14))
        directory = self.queued("picked", clock)
        with self.assertRaises(EOFError):
            self.run_wait(directory, clock, SHORT, done=False, between=lambda _: (
                self.launch(holders[1], 20), (_ for _ in ()).throw(EOFError)))
        _, polls, _, _ = self.run_wait(directory, clock, lambda c: SHORT if c.mono < START + 30.0 else ROOMY)
        self.assertEqual((clock.sleeps, polls), ([14.0, 16.0], [14.0, 30.0]))
        self.assertEqual(self.wait_kinds("picked"), [(START, START + 30.0, "memory")])
        self.finish(*holders)

        for name, change in (("stopped", {"state": "stopped", "slot_waiting": False}),
                             ("replaced", {"pid": os.getpid() + 99})):
            with self.subTest(owner=name):
                taken = lambda c, s: (FAST(c, s), record.save_state(
                    config.RUNS / name, {**record.read_state(config.RUNS / name), **change}))
                with self.assertRaises(record.StopRequested):
                    self.memory_wait(name, SHORT, on_sleep=taken, done=False)
                self.assertEqual(history.get(name)["slot_wait_seconds"], 14.0)
                self.assertLessEqual(change.items(), record.read_state(config.RUNS / name).items())

    def test_worker_relief_rechecks_when_host_stays_busy(self):
        def write_scope(scope, weight, used_us, wait_us):
            scope.mkdir(parents=True, exist_ok=True)
            if weight is not None:
                (scope / "cpu.weight").write_text(f"{weight}\n")
            if used_us is not None:
                (scope / "cpu.stat").write_text(f"usage_usec {used_us}\n")
            if wait_us is not None:
                (scope / "cpu.pressure").write_text(
                    f"some avg10=0.00 avg60=0.00 avg300=0.00 total={wait_us}\n"
                    f"full avg10=0.00 avg60=0.00 avg300=0.00 total={wait_us}\n")

        def run_case(name, steps, readings, *, weight=1, idle=None, setup=None, mutate=None, injected=False):
            runs = self.root / f"runs-{name}"
            scope = runs / "builder.scope"
            totals = [100_000, 100_000]
            write_scope(scope, weight, *totals)
            setup and setup(runs, scope)

            def on_sleep(clock, seconds):
                clock.advance(seconds, idle_ticks=0)
                use_rate, wait_rate = steps[min(len(clock.sleeps) - 1, len(steps) - 1)]
                totals[0] += round(use_rate * seconds * 1e6)
                totals[1] += round(wait_rate * seconds * 1e6)
                if (scope / "cpu.stat").exists():
                    (scope / "cpu.stat").write_text(f"usage_usec {totals[0]}\n")
                if (scope / "cpu.pressure").exists():
                    (scope / "cpu.pressure").write_text(
                        f"some avg10=0.00 avg60=0.00 avg300=0.00 total={totals[1]}\n"
                        f"full avg10=0.00 avg60=0.00 avg300=0.00 total={totals[1]}\n")
                mutate and mutate(runs, scope, len(clock.sleeps), seconds)

            clock = FakeClock(on_sleep)
            env = {"AK_HOST_READINGS": json.dumps(STARVED)} if injected else {}
            locator = (lambda: self.fail("live cgroup read")) if injected else (lambda: runs)
            with patch.dict(os.environ, env), patch.object(gate.orch, "run_slice_cgroup", locator):
                state, polls, pickups, idles = self.run_wait(self.queued(name, clock), clock, readings, idle=idle)
            return state, clock, polls, pickups, idles

        # Lower-weight builder gaining 0.6 cores vs 0.2 stall (or exact equality) rechecks at 6 s with zero host idle.
        for tag, rates in (("relief", (0.6, 0.2)), ("equal", (0.4, 0.4))):
            with self.subTest(case=tag):
                state, clock, polls, pickups, idles = run_case(
                    f"b-{tag}", [rates], lambda c: STARVED if c.mono == START else HOST)
                self.assertEqual((state["state"], clock.sleeps, polls, pickups, idles,
                                  history.get(f"b-{tag}")["slot_wait_seconds"], self.wait_kinds(f"b-{tag}")),
                                 ("running", [6.0], [0.0, 6.0], [(6.0, None)], [0.0, 6.0], 6.0, [(START, START + 6.0, "cpu")]))

        # Pressure through the first step delays the early recheck until step 2 (12 s).
        _, clock, polls, pickups, idles = run_case(
            "b-step2", [(0.2, 0.6), (0.6, 0.2)], lambda c: STARVED if c.mono < START + 12.0 else HOST)
        self.assertEqual((clock.sleeps, polls, pickups, idles, history.get("b-step2")["slot_wait_seconds"],
                          self.wait_kinds("b-step2")),
                         ([6.0, 6.0], [0.0, 12.0], [(12.0, None)], [0.0, 6.0, 12.0], 12.0, [(START, START + 12.0, "cpu")]))

        # If memory falls (or CPU stays starved) on that first recheck, keep the original 30 s deadline and actual wait.
        for tag, after_6, kinds in (
                ("mem-fall", {**HOST, "free_mb": 256.0}, [(START, START + 6.0, "cpu"), (START + 6.0, START + 30.0, "memory")]),
                ("false-pos", STARVED, [(START, START + 30.0, "cpu")])):
            with self.subTest(case=tag):
                _, clock, polls, _, idles = run_case(
                    f"b-{tag}", [(0.6, 0.2)],
                    lambda c, a=after_6: STARVED if c.mono == START else (a if c.mono < START + 30.0 else HOST))
                self.assertEqual((clock.sleeps, polls, idles, history.get(f"b-{tag}")["slot_wait_seconds"],
                                  self.wait_kinds(f"b-{tag}")),
                                 ([6.0, 24.0], [0.0, 6.0, 30.0], [0.0, 6.0], 30.0, kinds))

        # Continued pressure, zero use, top-weight-only, stalled peer, missing/reset counters, damaged idle, and injected readings give no hint.
        lander_us, peer_us = [100_000], [100_000]
        for tag, steps, kw, sleeps in (
                ("continued", [(0.2, 0.6)], {}, [6.0] * 5),
                ("zero-use", [(0.0, 0.0)], {}, [6.0] * 5),
                ("top-weight", [(0.6, 0.2)], {"weight": host.CPU_WEIGHT_MAX}, [6.0] * 5),
                ("lander-busy", [(0.2, 0.6)], {
                    "setup": lambda r, _s: write_scope(r / "lander.scope", host.CPU_WEIGHT_MAX, lander_us[0], 0),
                    "mutate": lambda r, _s, _n, sec: (
                        lander_us.__setitem__(0, lander_us[0] + round(2.0 * sec * 1e6)),
                        write_scope(r / "lander.scope", host.CPU_WEIGHT_MAX, lander_us[0], 0))}, [6.0] * 5),
                ("stalled-peer", [(0.6, 0.2)], {
                    "setup": lambda r, _s: write_scope(r / "peer.scope", 1, 100_000, peer_us[0]),
                    "mutate": lambda r, _s, _n, sec: (
                        peer_us.__setitem__(0, peer_us[0] + round(0.5 * sec * 1e6)),
                        write_scope(r / "peer.scope", 1, 100_000, peer_us[0]))}, [6.0] * 5),
                ("no-stat", [(0.6, 0.2)], {"setup": lambda _r, s: (s / "cpu.stat").unlink()}, [6.0] * 5),
                ("no-pressure", [(0.6, 0.2)], {"setup": lambda _r, s: (s / "cpu.pressure").unlink()}, [6.0] * 5),
                ("no-weight", [(0.6, 0.2)], {"setup": lambda _r, s: (s / "cpu.weight").unlink()}, [6.0] * 5),
                ("lost-mid-step", [(0.6, 0.2)], {"mutate": lambda _r, s, n, _sec: n == 1 and (s / "cpu.pressure").unlink()}, [6.0] * 5),
                ("reset-stall", [(0.6, 0.2)], {
                    "setup": lambda _r, s: write_scope(s, 1, 100_000, 10_000_000),
                    "mutate": lambda _r, s, n, _sec: write_scope(s, None, None, 10_000_000 - n * 1_000_000)}, [6.0] * 5),
                ("bad-idle", [(0.6, 0.2)], {"idle": lambda c, n: c.reading() if n == 1 else None}, [6.0, 24.0]),
                ("injected", [(0.6, 0.2)], {"injected": True}, [6.0] * 5)):
            with self.subTest(case=tag):
                _, clock, polls, _, _ = run_case(
                    f"b-{tag}", steps, lambda c: STARVED if c.mono < START + 30.0 else HOST, **kw)
                self.assertEqual((clock.sleeps, polls, history.get(f"b-{tag}")["slot_wait_seconds"]),
                                 (sleeps, [0.0, 30.0], 30.0))

        # A delivery promoted to top weight mid-step discards that step's hint rather than spending the one early retry.
        for recover, want_sleeps, want_polls in (
                (False, [6.0] * 5, [0.0, 30.0]),
                (True, [6.0, 6.0], [0.0, 12.0])):
            with self.subTest(promoted_recover=recover):
                runs = self.root / f"runs-promo-{recover}"
                worker_s, delivery = runs / "worker.scope", runs / "delivery.scope"
                write_scope(worker_s, 1, 0, 0)
                write_scope(delivery, 1, 0, 0)

                def on_sleep(clock, seconds, rec=recover, w=worker_s, d=delivery):
                    clock.advance(seconds, idle_ticks=0)
                    elapsed = round(clock.mono - START)
                    working = max(0, elapsed - 6) if rec else 0
                    write_scope(w, 1, working * 600_000, (elapsed - working) * 600_000)
                    write_scope(d, host.CPU_WEIGHT_MAX, elapsed * 1_000_000, 0)

                clock = FakeClock(on_sleep)
                with patch.object(gate.orch, "run_slice_cgroup", lambda: runs):
                    _, polls, _, _ = self.run_wait(
                        self.queued(f"b-promo-{recover}", clock), clock,
                        lambda c, rec=recover: STARVED if c.mono < START + (12.0 if rec else 30.0) else HOST)
                self.assertEqual((clock.sleeps, polls, history.get(f"b-promo-{recover}")["slot_wait_seconds"]),
                                 (want_sleeps, want_polls, want_polls[-1]))


if __name__ == "__main__":
    unittest.main()
