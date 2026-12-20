"""A CPU-starved ordinary launch at the front rechecks at most once per SLOT_POLL when
`host.idle_reading` averages at least a tenth of nominal CPU idle across one probe step.
Offline: fake clocks, temporary Sandbox home, real gate admission and history accounting."""

import json
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, gate, history, host, record, run

START, TICKS, BOOT = 10_000.0, 100, 3600 * 10**9
SMALL = {"free_mb": 1433.6, "mem_total_mb": 2048, "cpus": 2, "load": 0.2, "slice_memory_pressure": 0}
LARGE = {"free_mb": 50_000.0, "mem_total_mb": 65_536, "cpus": 64, "load": 4.0, "slice_memory_pressure": 0}
HOST = {"free_mb": 8192.0, "mem_total_mb": 16_384, "cpus": 8, "load": 1.0, "slice_memory_pressure": 0}
STARVED = {**HOST, "building_cpu_used": 1, "building_cpu_waited": 4}


class FakeClock:
    def __init__(self, on_sleep=None):
        self.wall = self.mono = START
        self.boot_ns, self.idle_ticks, self.clk_tck, self.sleeps, self._on_sleep = BOOT, 500_000, TICKS, [], on_sleep

    time = lambda self: self.wall
    monotonic = lambda self: self.mono
    reading = lambda self: host.IdleReading(self.boot_ns, self.idle_ticks, self.clk_tck)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self._on_sleep(self, seconds) if self._on_sleep else self.advance(seconds)

    def advance(self, seconds, *, idle_ticks=0, boot_ns=None):
        self.wall, self.mono = self.wall + seconds, self.mono + seconds
        self.boot_ns += int(seconds * 10**9) if boot_ns is None else boot_ns
        self.idle_ticks += idle_ticks


class CapacityCpuWake(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {}))
        for var in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_HOST_READINGS"):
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

    def run_wait(self, directory, clock, readings, *, idle=None, between=..., validate=None):
        polls, pickups, idles = [], [], []
        def read_host(*_a, **_kw):
            polls.append(clock.mono - START)
            return readings(clock) if callable(readings) else readings
        def read_idle():
            idles.append(clock.mono - START)
            return idle(clock, len(idles)) if callable(idle) else clock.reading()
        cb = (lambda b: pickups.append((clock.mono - START, b))) if between is ... else between
        with patch.object(gate, "time", clock), patch.object(history, "time", clock), \
                patch.object(host, "host_readings", side_effect=read_host), \
                patch.object(host, "idle_reading", side_effect=read_idle):
            state = gate.wait_for_slot(directory, between=cb, validate=validate)
        return state, polls, pickups, idles

    def test_small_and_large_host_threshold_and_early_wake(self):
        for tag, base, below, exact in (("small", SMALL, 119, 120), ("large", LARGE, 3839, 3840)):
            with self.subTest(host=tag):
                clock = FakeClock(lambda c, s, b=below, e=exact: c.advance(s, idle_ticks=b if len(c.sleeps) == 1 else e))
                run_dir = self.queued(f"wake-{tag}", clock)
                before_keys = set(record.read_state(run_dir))
                state, polls, pickups, idles = self.run_wait(
                    run_dir, clock, lambda c, r=base: {**r, "building_cpu_used": 1, "building_cpu_waited": 3}
                    if c.mono < START + 12.0 else r)
                self.assertEqual((state["state"], clock.sleeps, polls, pickups, idles),
                                 ("running", [6.0, 6.0], [0.0, 12.0], [(12.0, None)], [0.0, 6.0, 12.0]))
                self.assertEqual((history.get(run_dir.name)["slot_wait_seconds"], self.wait_kinds(run_dir.name)),
                                 (12.0, [(START, START + 12.0, "cpu")]))
                self.assertTrue((run_dir / "log.txt").read_text().startswith("waited 0 min for a slot (cpu)\n"))
                self.assertEqual(set(json.loads((config.RUNS / ".slots.queue").read_text())),
                                 {"at", "running", "queue", "since", "took", "last_in", "turns"})
                self.assertEqual(set(record.read_state(run_dir)) - before_keys, {"slot_waited", "slot_started_at"})
                self.finish(run_dir)

    def test_false_positive_keeps_original_deadline_and_bounds_work(self):
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4)))
        run_dir = self.queued("false-pos", clock)
        _, polls, pickups, idles = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 36.0 else HOST)
        self.assertEqual((clock.sleeps, polls, pickups, idles),
                         ([6.0, 24.0, 6.0], [0.0, 6.0, 30.0, 36.0],
                          [(6.0, None), (30.0, None), (36.0, None)], [0.0, 6.0, 30.0, 36.0]))
        self.assertEqual((history.get(run_dir.name)["slot_wait_seconds"], self.wait_kinds(run_dir.name)),
                         (36.0, [(START, START + 36.0, "cpu")]))
        self.finish(run_dir)

        # Slow early refusal finishing past the original 30s deadline runs the overdue poll immediately.
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4)))
        slow_dir = self.queued("slow-refusal", clock)
        def slow_readings(c):
            now = c.mono - START
            if now == 6.0:
                c.advance(26.0, idle_ticks=26 * TICKS * 4)
            return STARVED if now < 30.0 else HOST
        _, polls, _, _ = self.run_wait(slow_dir, clock, slow_readings)
        self.assertEqual((clock.sleeps, polls, history.get(slow_dir.name)["slot_wait_seconds"]),
                         ([6.0], [0.0, 6.0, 32.0], 32.0))
        self.finish(slow_dir)

        # Version pickup at the early wake preserves the original 30s deadline across exec re-entry.
        clock, picked = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4))), []
        up_dir = self.queued("pickup-wake", clock)
        class ExecRequested(Exception):
            pass
        def pickup(counted):
            if not picked:
                picked.append(clock.mono - START)
                run.pickup_while_queued(up_dir, counted, execv=lambda *_: (_ for _ in ()).throw(ExecRequested),
                                        current="new")
        polls = []
        with patch.object(gate, "time", clock), patch.object(history, "time", clock), \
                patch.object(host, "idle_reading", side_effect=clock.reading), \
                patch.object(host, "host_readings", side_effect=lambda *_, **__: (
                    polls.append(clock.mono - START), STARVED if clock.mono < START + 30.0 else HOST)[1]), \
                patch.object(run, "_PICKUP_START", "old"), \
                patch.dict(os.environ, {config.RUN_DIR_ENV: str(up_dir)}), \
                patch.object(sys, "argv", ["ak", "run", "task.md", "--bg"]):
            try:
                gate.wait_for_slot(up_dir, between=pickup)
            except ExecRequested:
                state = gate.wait_for_slot(up_dir, between=lambda _: None)
        self.assertEqual((state["state"], picked, clock.sleeps, polls,
                          history.get(up_dir.name)["slot_wait_seconds"]),
                         ("running", [6.0], [6.0, 24.0], [0.0, 6.0, 30.0], 30.0))
        self.assertNotIn(gate._CPU_RETRY_ENV, os.environ)

    def test_memory_falling_refuses_early_recheck_and_returns_to_ordinary_wait(self):
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * SMALL["cpus"])))
        run_dir = self.queued("mem-fall", clock)
        _, polls, _, idles = self.run_wait(
            run_dir, clock, lambda c: {**SMALL, "building_cpu_used": 1, "building_cpu_waited": 3}
            if c.mono == START else ({**SMALL, "free_mb": 256.0} if c.mono < START + 60.0 else SMALL))
        self.assertEqual((clock.sleeps, polls, idles), ([6.0, 24.0, 30.0], [0.0, 6.0, 30.0, 60.0], [0.0, 6.0]))
        self.assertEqual((history.get(run_dir.name)["slot_wait_seconds"], self.wait_kinds(run_dir.name)),
                         (60.0, [(START, START + 6.0, "cpu"), (START + 6.0, START + 60.0, "memory")]))
        self.assertTrue((run_dir / "log.txt").read_text().startswith("waited 1 min for a slot (memory)\n"))

    def test_continuous_pressure_uses_bounded_probes_and_normal_poll(self):
        clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 0.4)))
        run_dir = self.queued("cont-cpu", clock)
        _, polls, pickups, idles = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
        self.assertEqual((clock.sleeps, polls, pickups, idles, history.get(run_dir.name)["slot_wait_seconds"]),
                         ([6.0] * 5, [0.0, 30.0], [(30.0, None)], [0.0, 6.0, 12.0, 18.0, 24.0], 30.0))

    def test_changed_ownership_stops_on_early_recheck(self):
        for tag, change in (("stopped", {"state": "stopped", "slot_waiting": False}), ("replaced", {"pid": os.getpid() + 99})):
            with self.subTest(owner=tag):
                clock = FakeClock(lambda c, s, ch=change: (
                    c.advance(s, idle_ticks=int(s * TICKS * 4)),
                    record.save_state(run_dir, {**record.read_state(run_dir), **ch})))
                run_dir = self.queued(f"own-{tag}", clock)
                with self.assertRaises(record.StopRequested):
                    self.run_wait(run_dir, clock, lambda c: STARVED if c.mono == START else HOST)
                self.assertEqual((clock.sleeps, history.get(run_dir.name)["slot_wait_seconds"]), ([6.0], 6.0))
                self.assertLessEqual(change.items(), record.read_state(run_dir).items())

    def test_promotion_from_behind_and_demotion_on_early_recheck(self):
        clock = FakeClock(lambda c, s: (
            c.advance(s, idle_ticks=int(s * TICKS * 4)),
            len(c.sleeps) == 1 and (
                self.finish(ahead),
                (config.RUNS / ".slots.queue").write_text(json.dumps({"at": c.wall, "queue": ["behind-run"]})))))
        ahead = self.queued("ahead-run", clock, queued_at=START - 10.0)
        run_dir = self.queued("behind-run", clock)
        _, polls, _, idles = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 36.0 else HOST)
        self.assertEqual((clock.sleeps, polls, idles, history.get(run_dir.name)["slot_wait_seconds"]),
                         ([30.0, 6.0], [30.0, 36.0], [30.0, 36.0], 36.0))
        self.finish(run_dir)

        handed = []
        class HandedOff(Exception):
            pass
        clock = FakeClock(lambda c, s: (
            c.advance(s, idle_ticks=int(s * TICKS * 4)),
            (config.RUNS / ".slots.queue").write_text(json.dumps({"at": c.wall, "queue": ["first-run", "demoted"]}))))
        run_dir = self.queued("demoted", clock)
        with self.assertRaises(HandedOff):
            self.run_wait(run_dir, clock, STARVED, between=lambda cnt: (
                handed.append((clock.mono - START, cnt)), (_ for _ in ()).throw(HandedOff)))
        self.assertEqual((clock.sleeps, handed, record.read_state(run_dir)["state"]),
                         ([6.0], [(6.0, (START, START + 6.0))], "queued"))

    def test_ordinary_timing_for_non_cpu_stale_reason_and_non_ordinary_callers(self):
        cases = (
            ("count", {"AK_MAX_RUNS": "1"}, HOST, {}, ..., None, True, False),
            ("load", {"AK_MAX_LOAD": "4"}, {**HOST, "load": 10.0}, {}, ..., None, False, False),
            ("memory", {}, {**SMALL, "free_mb": 256.0}, {}, ..., None, False, False),
            ("unit-mem", {}, {**HOST, "unit_memory_current_mb": 950.0, "unit_memory_high_mb": 1000.0}, {}, ..., None, False, False),
            ("stale-cpu", {}, HOST, {"slot_wait_kind": "cpu", "slot_wait_reason": "waiting for the runs' CPU"}, ..., None, False, True),
            ("no-between", {}, STARVED, {}, None, None, False, False),
            ("validate", {}, STARVED, {}, ..., lambda _s: None, False, False),
            ("bad-cpus", {}, {**STARVED, "cpus": 0}, {}, ..., None, False, False),
        )
        for name, env, hold, extra, between, validate, holder, steady in cases:
            with self.subTest(case=name), patch.dict(os.environ, env):
                holder_dir = None
                clock = FakeClock(lambda c, s: (c.advance(s, idle_ticks=int(s * TICKS * 4)), holder_dir and self.finish(holder_dir)))
                if holder:
                    holder_dir = self.queued(f"hold-{name}", clock, state="running", slot_waiting=False)
                if steady:
                    (config.RUNS / ".slots.queue").write_text(json.dumps(
                        {"at": clock.wall, "running": 0, "queue": [], "since": 0, "took": [], "last_in": clock.wall, "turns": []}))
                run_dir = self.queued(f"ord-{name}", clock, **extra)
                with patch.object(history, "recent_peak_rss_mb", return_value=None if steady else 200.0):
                    _, _, _, idles = self.run_wait(
                        run_dir, clock, lambda c, h=hold: h if c.mono == START else HOST, between=between, validate=validate)
                self.assertEqual((clock.sleeps, idles), ([30.0], []))
                self.finish(run_dir)

    def test_damaged_readings_clock_changes_and_oversleep_fall_back_to_plain_wait(self):
        damaged = (
            ("missing-before", lambda c, n: None, [30.0]),
            ("missing-after", lambda c, n: c.reading() if n == 1 else None, [6.0, 24.0]),
            ("changed-rate", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks, TICKS if n == 1 else 250), [6.0, 24.0]),
            ("reset-ticks", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks if n == 1 else 0, TICKS), [6.0, 24.0]),
            ("backward-boot", lambda c, n: host.IdleReading(c.boot_ns if n == 1 else c.boot_ns - 10**10, c.idle_ticks, TICKS), [6.0, 24.0]),
            ("same-boot", lambda c, n: host.IdleReading(BOOT, c.idle_ticks, TICKS), [6.0, 24.0]),
            ("tiny-boot", lambda c, n: host.IdleReading(BOOT + (0 if n == 1 else 10**6), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("suspend-boot", lambda c, n: host.IdleReading(c.boot_ns + (0 if n == 1 else 12 * 10**9), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("jumped-boot", lambda c, n: host.IdleReading(BOOT + (0 if n == 1 else 60 * 10**9), c.idle_ticks, TICKS), [6.0, 24.0]),
            ("impossible-idle", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks + (0 if n == 1 else 6 * TICKS * 9), TICKS), [6.0, 24.0]),
            ("bad-reading", lambda c, n: host.IdleReading(c.boot_ns, c.idle_ticks, 0), [30.0]),
        )
        for name, reader, expected in damaged:
            with self.subTest(case=name):
                clock = FakeClock(lambda c, s: c.advance(s, idle_ticks=int(s * TICKS * 4)))
                run_dir = self.queued(f"dmg-{name}", clock)
                _, polls, _, _ = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 30.0 else HOST, idle=reader)
                self.assertEqual((clock.sleeps, polls, history.get(run_dir.name)["slot_wait_seconds"]), (expected, [0.0, 30.0], 30.0))
                self.finish(run_dir)
        for shift in (-60.0, 60.0):
            with self.subTest(wall_shift=shift):
                clock = FakeClock(lambda c, s, d=shift: (c.advance(s), setattr(c, "wall", c.wall + d)))
                run_dir = self.queued(f"wall-{int(shift)}", clock)
                _, polls, _, _ = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
                self.assertEqual((clock.sleeps, polls), ([6.0] * 5, [0.0, 30.0]))
                self.finish(run_dir)
        clock = FakeClock(lambda c, s: c.advance(35.0, idle_ticks=35 * TICKS * 4))
        run_dir = self.queued("oversleep", clock)
        _, polls, _, idles = self.run_wait(run_dir, clock, lambda c: STARVED if c.mono < START + 30.0 else HOST)
        self.assertEqual((clock.sleeps, polls, idles, history.get(run_dir.name)["slot_wait_seconds"]),
                         ([6.0], [0.0, 35.0], [0.0], 35.0))
        self.finish(run_dir)

        # Linux floors cumulative idle ns per read: 1201 ticks over 6.004s on 2 CPUs is valid, 1202 impossible.
        for tag, extra_ticks, expected_polls in (("valid-floor", 1201, [0.0, 6.004]), ("over-floor", 1202, [0.0, 30.004])):
            with self.subTest(rounding=tag):
                clock = FakeClock(lambda c, s, t=extra_ticks: c.advance(s + 0.004, idle_ticks=t))
                run_dir = self.queued(f"round-{tag}", clock)
                _, polls, _, _ = self.run_wait(
                    run_dir, clock, lambda c: {**SMALL, "building_cpu_used": 1, "building_cpu_waited": 3}
                    if c.mono == START else SMALL)
                self.assertEqual([round(p, 3) for p in polls], expected_polls)
                self.finish(run_dir)


if __name__ == "__main__":
    unittest.main()
