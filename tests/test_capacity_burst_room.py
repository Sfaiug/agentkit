"""A burst of overlapping starts keeps room for the physical reserve after the next measured peak."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from fixtures.sandbox import Sandbox  # noqa: E402
from agentkit import config, gate, history, launch_memory, memory_forecast, record, stuck, worker  # noqa: E402

NOW = 10 * 86400
OWNER = {"pid": 999999, "process_identity": {"boot": "test", "ticks": 1}}
VM = {"free_mb": 2000, "mem_total_mb": 5000, "cpus": 4, "load": 0.2, "slice_memory_pressure": 0}


class CapacityBurstRoom(Sandbox):
    def setUp(self):
        super().setUp()
        for var in ("AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS", "AK_HOST_READINGS"):
            os.environ.pop(var, None)
        self.now = NOW
        self.samples = 0
        self.stack.enter_context(patch.object(gate.time, "time", lambda: self.now))
        self.stack.enter_context(patch.object(history.time, "time", lambda: self.now))
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", 30))
        self.stack.enter_context(patch.object(gate, "STARTING", 180))
        self.stack.enter_context(patch.object(gate, "frozen_runs", return_value=0))
        self.stack.enter_context(patch.object(record, "process_owner", return_value=dict(OWNER)))
        self.stack.enter_context(patch.object(
            record, "process_active", side_effect=lambda s: s.get("state") == "running"))

    def measured(self, peak, *, run_id=None, state="pass", finished=NOW - 60):
        self.samples += 1
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT OR REPLACE INTO runs "
                       "(run_id, repo, final_state, finished_at, peak_rss_mb) "
                       "VALUES (?, 'acme', ?, ?, ?)",
                       (run_id or f"m{self.samples}", state, finished, peak))

    def queued(self, name, at, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        state = {"run_id": name, "state": "queued", "slot_waiting": True, "run_depth": 0,
                 "queued_at": at, "started_at": at, "round_summaries": [], **OWNER, **extra}
        record.save_state(directory, state)
        return directory

    def claim(self, name, readings):
        directory = config.RUNS / name
        state = record.read_state(directory)
        admitted = gate.claim_slot(state, readings)
        record.save_state(directory, state)
        return admitted, record.read_state(directory)

    def finish(self, name):
        with record.record(config.RUNS / name) as state:
            state.update(state="pass", slot_waiting=False)

    def mark_launched(self, name, mtime):
        path = config.RUNS / name / worker.LAUNCHED
        path.touch()
        os.utime(path, (mtime, mtime))

    def test_trial_prices_first_and_later_launches_separately(self):
        a, b = "/team-a/acme", "/team-b/acme"
        for i, peak in enumerate((400, 400, 500, 500, 400)):
            self.queued(f"m{i}", NOW - 300, repo=a if i < 4 else b)
            self.measured(peak, run_id=f"m{i}")
        slot = NOW - 240
        stamp = (NOW - 5) * 10**9 + 1
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(launch_memory.SCHEMA)

            def sample(name, first, peak, at=stamp, observed=7):
                db.execute("INSERT INTO launch_memory VALUES (?, 'test', ?, ?, ?, ?, ?, 100, ?)",
                           (name, slot, at, observed, "executor" if first else "reviewer", first, peak))

            for i in range(4):
                sample(f"m{i}", 1, 180, (NOW - 200 + i) * 10**9)
                sample("m4", 0, 120, (NOW - 150 + i) * 10**9)
            sample("m4", 1, 300, (NOW - 200) * 10**9)
            sample("partial", 1, 200)
            sample("bad", 0, "unknown")
            sample("future", 0, 200, NOW * 10**9 + 1)
            # The sampler has raised both launch peaks since the gate read memory.
            sample("first", 1, 600)
            sample("retry", 0, 900)
            sample("tie", 0, 150)
            sample("tie", 0, 200, observed=8)
            sample("old", 0, 200, stamp - 1)

        prices = history.PeakPrices()
        self.assertEqual(history.recent_peak_rss_mb(prices), 400)
        self.assertEqual(prices, {a: 500})
        first = dict(OWNER, run_id="first", repo=a, slot_started_at=slot, step="executor", step_at=NOW - 10)
        retry = dict(first, run_id="retry", repo=b, step="reviewer")
        starters = [(first, stamp, 150, 350), (retry, stamp, 700, 0),
                    (dict(retry, run_id="tie"), stamp, 300, 100),
                    (dict(retry, run_id="old"), stamp, 350, 50),
                    (dict(first, run_id="missing"), stamp, 200, 300),
                    (dict(first, run_id="waiting"), None, 0, 500)]
        self.now += 8 * 86400
        with patch.object(history, "forecast_inputs", wraps=history.forecast_inputs) as inputs:
            trial = memory_forecast.project(prices, {"repo": a}, 500, starters)
        inputs.assert_called_once_with(prices, {a, b})
        # Four starts at 180 from 500, four increases of 20 from the original median of 400.
        key = dict(boot="test", launched_ns=stamp, observed_ns=7)
        self.assertEqual(trial, (281.25, (131.25 + 140.234375 + 950, 6), {
            "startup_mb": 281.25, "starters": [
                dict(key, run_id="first", startup_mb=281.25),
                dict(key, run_id="retry", growth_mb=140.234375),
                None, None, None, None]}))
        aliases = [(dict(holder), at, measured, live) for holder, at, measured, live in starters]
        self.assertEqual(memory_forecast.project(prices, {"repo": a}, 500, starters + aliases), trial)

        # Only one start on b. A first worker on a can already be past its forecast.
        partial = dict(first, run_id="partial", repo=b)
        self.assertEqual(memory_forecast.project(prices, {"repo": b}, 400, [
            (first, stamp, 300, 200), (partial, stamp, 150, 250)])[:2], (400, (250, 1)))
        for holder, at in ((dict(retry, run_id="bad"), stamp),
                           (dict(retry, run_id="future"), NOW * 10**9 + 1),
                           (dict(retry, slot_started_at=slot + 1), stamp),
                           (dict(retry, process_identity={"boot": "prior"}), stamp),
                           (dict(retry, step="executor"), stamp),
                           (dict(retry, step_at=NOW), stamp)):
            with self.subTest(holder=holder):
                self.assertEqual(memory_forecast.project(prices, {}, 400, [(holder, at, 300, 100)]),
                                 (400, (100, 1), {"startup_mb": None, "starters": [None]}))

        history.path().unlink()
        self.assertEqual(memory_forecast.project(prices, {"repo": a}, 500, starters),
                         (500, (1300, 5), {"startup_mb": None, "starters": [None] * 6}))
        self.assertFalse(history.path().exists())

    def test_burst_leaves_reserve_after_next_peak_and_admits_after_release(self):
        self.measured(500)
        for index, name in enumerate(("r1", "r2", "r3"), 1):
            self.queued(name, NOW - 10 + index)
        self.assertTrue(self.claim("r1", VM)[0])
        # Exact equality after growth and peak (2000 - 500 - 500 == 1000) admits; 1 MiB less holds.
        admitted, state = self.claim("r2", {**VM, "free_mb": 1999})
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for memory · 2 G free, 1 starting run may take 0.5 G more, "
                          "a run needs 0.5 G above 1 G reserve", "memory"))
        self.assertTrue(self.claim("r2", VM)[0])
        # Third run in the same burst would leave 500 < 1000 reserve.
        admitted, state = self.claim("r3", VM)
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for memory · 2 G free, 2 starting runs may take 1 G more, "
                          "a run needs 0.5 G above 1 G reserve", "memory"))
        # Releasing one holder restores room for r3 and clears its prior wait state.
        self.finish("r1")
        admitted, state = self.claim("r3", VM)
        self.assertTrue(admitted)
        self.assertEqual(state["state"], "running")
        self.assertNotIn("slot_wait_reason", state)
        self.assertNotIn("slot_wait_kind", state)

    def test_first_run_minimum_progress_and_settled_or_old_partly_started_holders(self):
        self.measured(500)
        self.queued("solo", NOW - 5)
        # First run keeps existing minimum-progress admission even when free - peak < minimum.
        self.assertTrue(self.claim("solo", {**VM, "free_mb": 1200})[0])
        # Once solo has launched >= STARTING ago with partial RSS, it is not counted as starting.
        self.mark_launched("solo", NOW + 1)
        self.measured(200, run_id="solo", state="running", finished=None)
        self.now = NOW + 200
        self.queued("next", NOW + 1)
        self.assertTrue(self.claim("next", {**VM, "free_mb": 1200})[0])
        # Old partly-started solo is not double counted beside newly starting next (partial 200).
        self.measured(200, run_id="next", state="running", finished=None)
        self.queued("third", NOW + 2)
        admitted, state = self.claim("third", {**VM, "free_mb": 1799})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"],
                         "waiting for memory · 1.8 G free, 1 starting run may take 0.3 G more, "
                         "a run needs 0.5 G above 1 G reserve")
        self.assertTrue(self.claim("third", {**VM, "free_mb": 1800})[0])
        # A holder whose peak so far already reached the measured peak has zero remaining growth.
        for name in ("solo", "next", "third"):
            self.finish(name)
        self.measured(2000)
        self.measured(2000)
        self.queued("settled", NOW + 3)
        self.assertTrue(self.claim("settled", {"free_mb": 4500, "mem_total_mb": 16000, "cpus": 8})[0])
        self.measured(2000, run_id="settled", state="running", finished=None)
        self.queued("after-settled", NOW + 4)
        self.assertTrue(self.claim("after-settled",
                                   {"free_mb": 4500, "mem_total_mb": 16000, "cpus": 8})[0])

    def test_small_and_large_vms_explicit_limits_pins_and_zero_opt_out(self):
        # Small 2 GiB VM (reserve 409.6, peak 614.4): first admits at peak, second keeps reserve.
        small_peak = 2048 * 0.30
        self.measured(small_peak)
        small = {"free_mb": small_peak, "mem_total_mb": 2048, "cpus": 2}
        self.queued("s1", NOW - 2)
        self.queued("s2", NOW - 1)
        self.assertTrue(self.claim("s1", small)[0])
        self.measured(300.0, run_id="s1", state="running", finished=None)
        admitted, state = self.claim("s2", {**small, "free_mb": 1338.0})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_kind"], "memory")
        self.assertIn("above 0.4 G reserve", state["slot_wait_reason"])
        self.assertTrue(self.claim("s2", {**small, "free_mb": 1338.4})[0])
        for name in ("s1", "s2"):
            self.finish(name)
        # Fractional equality where float subtraction rounds under the 409.6 MiB reserve.
        for label, peak, free, count in (("pair", 500, 1409.6, 2), ("quad", 204.8, 1228.8, 4)):
            history.path().unlink()
            self.measured(peak)
            names = [f"{label}-{n}" for n in range(count + 1)]
            for index, name in enumerate(names):
                self.queued(name, NOW + index)
            for name in names[:-2]:
                self.assertTrue(self.claim(name, {**small, "free_mb": free})[0], name)
            self.assertFalse(self.claim(names[-2], {**small, "free_mb": free - 0.001})[0])
            self.assertTrue(self.claim(names[-2], {**small, "free_mb": free})[0])
            self.assertFalse(self.claim(names[-1], {**small, "free_mb": free})[0])
            for name in names:
                self.finish(name)
        # Large 64 GiB VM (reserve 13107.2, peak 4096).
        history.path().unlink()
        self.measured(4096)
        large = {"free_mb": 21299.2, "mem_total_mb": 65536, "cpus": 8}
        for index, name in enumerate(("l1", "l2", "l3"), 1):
            self.queued(name, NOW + index)
        self.assertTrue(self.claim("l1", large)[0])
        self.assertTrue(self.claim("l2", large)[0])
        admitted, state = self.claim("l3", large)
        self.assertFalse(admitted)
        self.assertIn("above 12.8 G reserve", state["slot_wait_reason"])
        # Owner min_free_mb config, env precedence, zero opt-out, unit memory, max_runs and pins.
        (config.HOME / config.CONFIG_NAME).write_text("min_free_mb = 4096\n")
        self.assertTrue(self.claim("l3", large)[0])
        self.finish("l3")
        self.queued("l4", NOW + 4)
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "10000"}):
            self.assertFalse(self.claim("l4", {**large, "free_mb": 20000})[0])
        (config.HOME / config.CONFIG_NAME).write_text("min_free_mb = 0\n")
        self.assertTrue(self.claim("l4", {**large, "free_mb": 200})[0])
        self.finish("l4")
        (config.HOME / config.CONFIG_NAME).write_text("min_free_mb = 4096\n")
        self.queued("l4", NOW + 4)
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0"}):
            # Zero disables physical reserve; unit memory still holds.
            admitted, state = self.claim("l4", {**large, "free_mb": 200,
                                                "slice_memory_used_mb": 15000,
                                                "slice_memory_high_mb": 18000})
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_kind"], "unit memory")
            self.assertTrue(self.claim("l4", {**large, "free_mb": 200})[0])
        self.queued("l5", NOW + 5)
        with patch.dict(os.environ, {"AK_MAX_LOAD": "2"}):
            self.assertEqual(self.claim("l5", {**large, "load": 4})[1]["slot_wait_kind"], "load")
        self.assertEqual(
            self.claim("l5", {**large, "slice_memory_pressure": 15})[1]["slot_wait_kind"],
            "unit memory")

    def test_cold_start_absent_measurements_stall_green_and_priority_ordering(self):
        # Cold start (no peak history): paces with steady readings instead of reserve-plus-peak.
        self.queued("c1", NOW - 2)
        self.queued("c2", NOW - 1)
        self.assertTrue(self.claim("c1", VM)[0])
        admitted, state = self.claim("c2", VM)
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"], "waiting for steady readings · 2 G free")
        self.finish("c1")
        self.finish("c2")
        # Measured burst with two holders on 5000 MiB VM (free 2000, reserve 1000, peak 500).
        self.measured(500)
        for index, name in enumerate(("b1", "b2"), 1):
            self.queued(name, NOW + index)
            self.assertTrue(self.claim(name, VM)[0])
        # Missing free_mb fails open; missing mem_total_mb uses 3072 MiB fallback reserve.
        self.queued("nofree", NOW + 3)
        self.assertTrue(self.claim("nofree", {"mem_total_mb": 5000, "cpus": 4})[0])
        self.finish("nofree")
        self.queued("nototal", NOW + 4)
        admitted, state = self.claim("nototal", {"free_mb": 4500, "cpus": 4})
        self.assertFalse(admitted)
        self.assertIn("above 3 G reserve", state["slot_wait_reason"])
        # Green delivery bypasses the burst reserve check and queue head.
        self.queued("green", NOW + 5,
                    waiting_on={"line": "land-acme.lock", "joined": 1, "land": "tree"})
        self.assertTrue(self.claim("green", VM)[0])
        self.finish("green")
        # Stalled head escapes burst reserve when strain is clear, but not below physical minimum.
        with patch.object(stuck, "slot_stall", return_value="nototal"):
            admitted, state = self.claim("nototal", {**VM, "free_mb": 800})
            self.assertFalse(admitted)
            self.assertNotIn("slot_stall", state)
            admitted, state = self.claim("nototal", VM)
            self.assertTrue(admitted)
            self.assertIn("above 1 G reserve", state["slot_stall"])
        self.finish("nototal")
        # Priority ordering: --first and fix bypass count/load but still respect burst reserve;
        # finished work (round_summaries) precedes fresh launches and respects count & burst room.
        self.queued("fresh", NOW + 6)
        self.queued("round2", NOW + 7, round_summaries=[{"round": 1, "verdict": "FAIL"}])
        self.queued("urgent", NOW + 8, first=True)
        self.assertEqual(self.claim("fresh", VM)[1]["slot_wait_kind"], "count")
        self.assertEqual(self.claim("round2", VM)[1]["slot_wait_kind"], "count")
        with patch.dict(os.environ, {"AK_MAX_LOAD": "1"}):
            admitted, state = self.claim("urgent", {**VM, "load": 9})
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_kind"], "memory")
            self.assertIn("above 1 G reserve", state["slot_wait_reason"])
            self.assertTrue(self.claim("urgent", {**VM, "free_mb": 2500, "load": 9})[0])
        self.finish("urgent")
        self.queued("fix", NOW + 9,
                    waiting_on={"line": "land-acme.lock", "joined": 1, "fix": {"line": "failed"}})
        self.assertEqual(self.claim("fix", VM)[1]["slot_wait_kind"], "memory")
        self.finish("fix")
        self.assertEqual(self.claim("fresh", VM)[1]["slot_wait_kind"], "count")
        self.assertEqual(self.claim("round2", VM)[1]["slot_wait_kind"], "memory")


if __name__ == "__main__":
    unittest.main()
