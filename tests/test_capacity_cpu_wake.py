"""A CPU-starved ordinary launch at the front rechecks at most once per SLOT_POLL when
`host.idle_reading` averages at least a tenth of nominal CPU idle across one probe step, and one
refused for load above a pinned maximum when `os.getloadavg` reads at or below that maximum.
Offline: fake clocks, temporary Sandbox home, real gate admission and history accounting."""

import json, os, sqlite3, sys, unittest
from contextlib import closing
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gate, history, host, record, run, waiter

START, TICKS, BOOT = 10_000.0, 100, 3600 * 10**9
SMALL = {"free_mb": 1433.6, "mem_total_mb": 2048, "cpus": 2, "load": 0.2, "slice_memory_pressure": 0}
LARGE = {"free_mb": 50_000.0, "mem_total_mb": 65_536, "cpus": 64, "load": 4.0, "slice_memory_pressure": 0}
HOST = {"free_mb": 8192.0, "mem_total_mb": 16_384, "cpus": 8, "load": 1.0, "slice_memory_pressure": 0}
STARVED = {**HOST, "building_cpu_used": 1, "building_cpu_waited": 4}
LOADED = {**HOST, "load": 10.0}
FAST = lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4))


class FakeClock:
    def __init__(self, on_sleep=FAST):
        self.wall = self.mono = START
        self.boot_ns, self.idle_ticks, self.clk_tck, self.sleeps, self._on_sleep = BOOT, 500_000, TICKS, [], on_sleep

    time, monotonic = (lambda self: self.wall), (lambda self: self.mono)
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
        self.enterContext(patch.object(history, "recent_peak_rss_mb", return_value=200.0))

    def queued(self, name, clock, **extra):
        directory = config.RUNS / name
        directory.mkdir()
        (directory / "log.txt").write_text("launch\n", encoding="utf-8")
        history.start_run(name, repo="acme", started_at=clock.wall)
        record.save_state(directory, {"run_id": name, "state": "queued", "slot_waiting": True,
                                      "queued_at": clock.wall, "run_depth": 0, **record.process_owner(), **extra})
        return directory

    def finish(self, directory):
        record.save_state(directory, {**record.read_state(directory), "state": "pass", "slot_waiting": False})

    def wait_kinds(self, run_id):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT started_at, ended_at, wait_kind FROM phases "
                              "WHERE run_id=? AND phase='slot wait' ORDER BY started_at", (run_id,)).fetchall()

    def run_wait(self, directory, clock, readings, *, idle=None, between=..., validate=None, done=True,
                 load=lambda _: 0.0):
        polls, pickups, idles = [], [], []
        self.looks = []     # when the cheap load was read; it reads calm unless a test says otherwise
        cb = (lambda b: pickups.append((clock.mono - START, b))) if between is ... else between
        with patch.object(gate, "time", clock), patch.object(history, "time", clock), \
                patch.object(host, "host_readings", side_effect=lambda *_, **__: (
                    polls.append(clock.mono - START), readings(clock) if callable(readings) else readings)[1]), \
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
        self.assertEqual((clock.sleeps, polls, idles, history.get("mem-fall")["slot_wait_seconds"], self.wait_kinds("mem-fall")),
                         ([6.0, 24.0, 30.0], [0.0, 6.0, 30.0, 60.0], [0.0, 6.0], 60.0, [(START, START + 6.0, "cpu"), (START + 6.0, START + 60.0, "memory")]))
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
            ("count", {"AK_MAX_RUNS": "1"}, HOST, {}, ..., None, True, False),
            ("load-injected", {"AK_MAX_LOAD": "4", "AK_HOST_READINGS": "{}"}, LOADED, {}, ..., None, False, False),
            ("load-frozen", {"AK_MAX_LOAD": "4"}, {**HOST, "load": 4.0}, {}, ..., None, True, False),
            ("load-no-between", {"AK_MAX_LOAD": "4"}, LOADED, {}, None, None, False, False),
            ("load-validate", {"AK_MAX_LOAD": "4"}, LOADED, {}, ..., lambda _s: None, False, False),
            ("load-and-memory", {"AK_MAX_LOAD": "4"}, {**LOADED, "free_mb": 256.0}, {}, ..., None, False, False),
            ("stale-load", {"AK_MAX_LOAD": "4"}, HOST, {"slot_wait_kind": "load", "slot_wait_reason": "waiting for the host to calm"}, ..., None, False, True),
            ("memory", {}, {**SMALL, "free_mb": 256.0}, {}, ..., None, False, False),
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
                    _, _, _, idles = self.run_wait(self.queued(f"ord-{name}", clock, **extra), clock,
                                                   lambda c, h=hold: h if c.mono == START else HOST, between=between, validate=validate)
                self.assertEqual((clock.sleeps, idles, self.looks), ([30.0], [], []))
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
        self.assertEqual((clock.sleeps, polls), ([6.0, 24.0, 30.0], [0.0, 6.0, 30.0, 60.0]))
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
                        polls.append(c.mono - START), busy if c.mono < START + 30.0 else HOST)[1], between=pickup)
                except EOFError as replaced:
                    if waiter.__file__ in (argv := replaced.args[0]):
                        with self.assertRaises(EOFError):
                            waiter.main(argv[4:])
        self.assertNotIn(gate._CPU_RETRY_ENV, os.environ)
        self.assertEqual(history.get(tag)["slot_wait_seconds"], polls[-1])
        return polls

    def test_a_load_wake_keeps_its_deadline_through_the_waiter(self):
        for seen in ("before", "during"):
            with self.subTest(seen=seen):
                self.assertEqual(self.waiter_trip(f"load-{seen}", LOADED, seen), [0.0, 12.0, 30.0])
                # A CPU wake carries no deadline there: its next poll starts at the front.
                self.assertEqual(self.waiter_trip(f"cpu-{seen}", STARVED, seen), [0.0, 12.0, 18.0, 42.0])


if __name__ == "__main__":
    unittest.main()
