"""Host memory reserve adapts to total RAM and guards launches against measured run peaks."""

from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, history, host, machines, readings, record, stuck  # noqa: E402

NOW = 10 * 86400
SMALL_TOTAL = 2048      # 2 GiB host: 20% reserve is 409.6 MiB (0.4 G)
PEAK = SMALL_TOTAL * 0.30   # 614.4 MiB (0.6 G)
SMALL = {"free_mb": 1433.6, "mem_total_mb": SMALL_TOTAL, "cpus": 2, "load": 0.2,
         "slice_memory_pressure": 0}


class CapacityHostReserve(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-host-reserve-", dir=REPO)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("HOME", "RUNS"):
            self.stack.enter_context(patch.object(config, name, self.root / name.lower()))
        config.HOME.mkdir()
        config.RUNS.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {"HOME": str(self.root)}))
        for var in ("AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS", "AK_HOST_READINGS"):
            os.environ.pop(var, None)
        self.stack.enter_context(patch.object(history.time, "time", return_value=NOW))
        self.stack.enter_context(patch.object(record, "process_owner", return_value={"pid": 1}))
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", 0))
        self.samples = 0

    def measured(self, peak=PEAK):
        self.samples += 1
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.SCHEMA)
            db.execute("INSERT INTO runs (run_id, repo, final_state, finished_at, peak_rss_mb) "
                       "VALUES (?, 'acme', 'pass', ?, ?)", (f"m{self.samples}", NOW - 60, peak))

    def claim(self, readings, *, state=None):
        state = {"run_id": "r", "run_depth": 0} if state is None else state
        state.setdefault("run_id", "r")
        state.setdefault("run_depth", 0)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}):
            return gate.claim_slot(state), state

    def write_config(self, text):
        (config.HOME / config.CONFIG_NAME).write_text(text)

    def test_default_reserve_scales_for_small_and_large_hosts_and_falls_back(self):
        for total, expected in ((2048, 409.6), (4096, 819.2), (8192, 1638.4),
                                (16384, 3276.8), (65536, 13107.2)):
            with self.subTest(total=total):
                self.assertAlmostEqual(config.min_free_mb(total), expected)
                self.assertAlmostEqual(gate.resource_limits({"mem_total_mb": total})[0], expected)
        for bad in (0, -2048, float("nan"), float("inf"), float("-inf"), True, False, "2048"):
            with self.subTest(bad=bad):
                self.assertEqual(config.min_free_mb(bad), 3072)
        with patch.object(host, "memory_mb", return_value=2048.0):
            self.assertAlmostEqual(config.min_free_mb(), 409.6)
        for unread in (None, 0, -1, float("nan")):
            with self.subTest(unread=unread), patch.object(host, "memory_mb", return_value=unread):
                self.assertEqual(config.min_free_mb(), 3072)
        with patch.object(host, "memory_mb", side_effect=AssertionError("must not read host")):
            self.assertEqual(gate.resource_limits({"free_mb": 2048})[0], 3072)
            self.assertEqual(gate.resource_limits({"free_mb": 2048, "mem_total_mb": 0})[0], 3072)

    def test_explicit_settings_and_env_precedence(self):
        self.write_config("min_free_mb = 410\n")
        self.assertEqual(config.min_free_mb(SMALL_TOTAL), 410)
        self.write_config("min_free_mb = 4096\n")
        self.assertEqual(config.min_free_mb(SMALL_TOTAL), 4096)
        admitted, state = self.claim(SMALL)
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for memory · 1.4 G free, needs 4 G", "memory"))
        self.write_config("min_free_mb = 0\n")
        self.assertEqual(config.min_free_mb(SMALL_TOTAL), 0)
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "1024"}):
            self.assertEqual(config.min_free_mb(SMALL_TOTAL), 1024)
        self.write_config("min_free_mb = 512\n")
        for raw, expected in (("0", 0), ("4096", 4096)):
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": raw}):
                self.assertEqual(config.min_free_mb(SMALL_TOTAL), expected)

    def test_small_large_missing_zero_and_changing_pressure_at_gate(self):
        # Clear 2 GiB host admits at 1.4 G free and at exact 20%, holds below 20%.
        self.assertTrue(self.claim(SMALL)[0])
        self.assertTrue(self.claim({**SMALL, "free_mb": 409.6})[0])
        admitted, state = self.claim({**SMALL, "free_mb": 307.2})
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for memory · 0.3 G free, needs 0.4 G", "memory"))
        # Large 64 GiB host keeps 20% (12.8 G) reserve.
        large = {"free_mb": 10240, "mem_total_mb": 65536, "cpus": 8}
        admitted, state = self.claim(large)
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"], "waiting for memory · 10 G free, needs 12.8 G")
        self.assertTrue(self.claim({**large, "free_mb": 13107.2})[0])
        # Missing or zero total keeps 3 G fallback; missing free_mb fails open.
        for readings in ({"free_mb": 2048, "cpus": 2},
                         {"free_mb": 2048, "mem_total_mb": 0, "cpus": 2}):
            admitted, state = self.claim(readings)
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_reason"], "waiting for memory · 2 G free, needs 3 G")
        self.assertTrue(self.claim({"mem_total_mb": SMALL_TOTAL, "cpus": 2})[0])
        # Changing memory pressure holds above 10% and recovers at or below 10%.
        admitted, state = self.claim({**SMALL, "slice_memory_pressure": 15})
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for ak's memory · pressure 15%, limit 10%", "unit memory"))
        self.assertTrue(self.claim({**SMALL, "slice_memory_pressure": 10}, state=state)[0])

    def test_measured_peak_guards_launch_with_and_without_roomy_unit_and_recovers(self):
        self.measured(PEAK)
        tight_free = {**SMALL, "free_mb": SMALL_TOTAL * 0.21}
        roomy_unit = {**tight_free, "slice_memory_used_mb": 100, "slice_memory_high_mb": 1800}
        real_peak = history.recent_peak_rss_mb
        for name, readings in (("no-unit", tight_free), ("roomy-unit", roomy_unit)):
            with self.subTest(case=name), \
                    patch.object(history, "recent_peak_rss_mb", wraps=real_peak) as spy:
                admitted, state = self.claim(readings)
                self.assertEqual(spy.call_count, 1)
                self.assertFalse(admitted)
                self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                                 ("waiting for memory · 0.4 G free, a run needs 0.6 G", "memory"))
        # Below physical minimum keeps the physical minimum reason intact.
        admitted, state = self.claim({**SMALL, "free_mb": 307.2})
        self.assertFalse(admitted)
        self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                         ("waiting for memory · 0.3 G free, needs 0.4 G", "memory"))
        # Equality admits, recovery clears prior wait reason and kind, missing free fails open.
        admitted, state = self.claim(tight_free)
        self.assertFalse(admitted)
        self.assertTrue(self.claim({**SMALL, "free_mb": PEAK}, state=state)[0])
        self.assertEqual(state["state"], "running")
        self.assertNotIn("slot_wait_reason", state)
        self.assertNotIn("slot_wait_kind", state)
        self.assertTrue(self.claim({"mem_total_mb": SMALL_TOTAL, "cpus": 2})[0])

    def test_starting_growth_counted_once_against_minimum_peak_and_reserve(self):
        self.measured(PEAK)
        with patch.object(gate, "_slot_census", return_value=([{"run_id": "other"}], 0, [], {})), \
                patch.object(history, "peaks_so_far", return_value={"other": 300.0}):
            # Starting growth is 614.4 - 300 = 314.4 MiB.
            admitted, state = self.claim({**SMALL, "free_mb": 700})
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_reason"],
                             "waiting for memory · 0.7 G free, 1 starting run may take 0.3 G more, "
                             "needs 0.4 G")
            admitted, state = self.claim({**SMALL, "free_mb": 800})
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_reason"],
                             "waiting for memory · 0.8 G free, 1 starting run may take 0.3 G more, "
                             "a run needs 0.6 G")
            # At exact peak after growth only the overlapping starts' reserve still holds.
            admitted, state = self.claim({**SMALL, "free_mb": 928.8})
            self.assertFalse(admitted)
            self.assertIn("above 0.4 G reserve", state["slot_wait_reason"])
            self.assertTrue(self.claim({**SMALL, "free_mb": 1338.4})[0])

    def test_a_filling_disk_holds_every_start_until_two_hours_of_work_fit(self):
        def disk(free, total=400):
            return {**SMALL, "disk_used_mb": (total - free) * 1024, "disk_free_mb": free * 1024}
        def reason(readings):
            admitted, state = self.claim(readings)
            return None if admitted else (state["slot_wait_reason"], state["slot_wait_kind"])
        def wait(free, needs):
            return f"waiting for disk · {free} free, needs {needs} while over 85% full", "disk"
        self.stack.enter_context(patch.object(config, "STATE", self.root))
        os.environ.pop("AGENTKIT_GC_DISK_PERCENT", None)
        self.assertEqual(reason(disk(4)), wait("4 G", "5 G"))
        self.assertEqual(reason(disk(5 - 1 / 1024)), wait("5119 M", "5120 M"))
        with patch.object(readings, "disk_hour", return_value=2561):
            self.assertEqual(reason(disk(4)), wait("4096 M", "5122 M"))
        self.assertEqual(reason({**disk(62, total=80), "virtiofs_free_mb": [2048]}), wait("2 G", "5 G"))
        self.assertIsNone(reason({**disk(69, total=80), "virtiofs_free_mb": [2048]}))
        for hour in range(168):
            # each day's worst hour is its noon: 1 to 6 G, and an odd day's 90
            fell = (90, *range(1, 7))[hour // 24] if hour % 24 == 12 else 0
            readings.keep(NOW - (167 - hour) * 3600 - 60, {machines.HERE: {
                "load": 1, "cores": 2, "memory_mb": 2048, "free_mb": 1024,
                "disk_mb": 400 * 1024, "disk_free_mb": (100 - fell) * 1024}})
        with patch.object(stuck, "slot_stall", return_value="r"):      # not even one stalled first
            self.assertEqual(reason(disk(11)), wait("11 G", "12 G"))
        self.assertIsNone(reason(disk(12)))
        self.assertEqual(reason(disk(10, total=70)), wait("10 G", "12 G"))
        self.assertIsNone(reason(disk(10.5, total=70)))
        self.assertIsNone(reason(disk(11, total=70)))     # no fuller than any disk may be

    def test_cold_start_and_independent_limits_unchanged(self):
        # Cold start (no peak history): 21% free admits, then steady-readings poll paces the next.
        tight_free = {**SMALL, "free_mb": SMALL_TOTAL * 0.21}
        with patch.object(gate, "SLOT_POLL", 30), patch.object(gate.time, "time", return_value=NOW):
            self.assertTrue(self.claim(tight_free, state={"run_id": "first"})[0])
            admitted, state = self.claim(tight_free, state={"run_id": "second"})
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_reason"], "waiting for steady readings · 0.4 G free")
        # Zero disables the free memory gate (minimum and measured peak), while unit headroom holds.
        self.measured(PEAK)
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0"}):
            self.assertTrue(self.claim({**SMALL, "free_mb": 200})[0])
            admitted, state = self.claim({**SMALL, "free_mb": 200, "slice_memory_used_mb": 1500,
                                          "slice_memory_high_mb": 1800})
            self.assertFalse(admitted)
            self.assertEqual((state["slot_wait_reason"], state["slot_wait_kind"]),
                             ("waiting for the unit's memory · 0.3 G left, a run needs 0.6 G",
                              "unit memory"))
        # Unit headroom, CPU starvation, pinned load, queue order, count cap and --first stay intact.
        for readings, env, extra, kind in (
                ({**SMALL, "slice_memory_used_mb": 1500, "slice_memory_high_mb": 1800},
                 {}, {}, "unit memory"),
                ({**SMALL, "building_cpu_used": 1, "building_cpu_waited": 3}, {}, {}, "cpu"),
                ({**SMALL, "load": 4}, {"AK_MAX_LOAD": "2"}, {}, "load"),
                (tight_free, {}, {"first": True}, "memory")):
            with self.subTest(kind=kind, extra=extra), patch.dict(os.environ, env):
                admitted, state = self.claim(readings, state=extra)
                self.assertFalse(admitted)
                self.assertEqual(state["slot_wait_kind"], kind)
        with patch.object(gate, "_slot_census", return_value=([], 1, [], {})):
            admitted, state = self.claim(SMALL)
            self.assertFalse(admitted)
            self.assertEqual(state["slot_wait_kind"], "count")

    def test_stall_escape_uses_actual_strain_alone_and_status_skips_history(self):
        self.measured(PEAK)
        tight_free = {**SMALL, "free_mb": SMALL_TOTAL * 0.21}
        with patch.object(stuck, "slot_stall", return_value="r"):
            # Above physical minimum, below measured peak, no pressure -> stall escape admits.
            admitted, state = self.claim(tight_free)
            self.assertTrue(admitted)
            self.assertEqual(state["slot_stall"],
                             "went in on a stall, past: waiting for memory · 0.4 G free, "
                             "a run needs 0.6 G")
            # Physical strain (below minimum or memory pressure) still holds without querying history.
            with patch.object(history, "recent_peak_rss_mb",
                              side_effect=AssertionError("strain must not query history")):
                admitted, state = self.claim({**SMALL, "free_mb": 307.2})
                self.assertFalse(admitted)
                self.assertEqual(state["slot_wait_reason"],
                                 "waiting for memory · 0.3 G free, needs 0.4 G")
                self.assertNotIn("slot_stall", state)
                admitted, state = self.claim({**SMALL, "slice_memory_pressure": 15})
                self.assertFalse(admitted)
                self.assertEqual(state["slot_wait_kind"], "unit memory")
                self.assertNotIn("slot_stall", state)
        # Displaying settings must not query history.
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(SMALL)}), \
                patch.object(gate, "_heavy_held", return_value=[]), \
                patch.object(history, "recent_peak_rss_mb",
                             side_effect=AssertionError("status must not query history")):
            line = gate.host_status_line()
        self.assertIn("≥ 0.4 G free", line)


if __name__ == "__main__":
    unittest.main()
