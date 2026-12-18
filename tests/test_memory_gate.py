"""The memory gate reads the nearest limit, outside reclaimable file cache."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, run  # noqa: E402
from agentkit import record


def gb(n):
    return str(int(n * 1024 * 1024 * 1024))


def write_cgroup(root, rel, high=None, current=None, stat=None):
    directory = root / rel
    directory.mkdir(parents=True, exist_ok=True)
    if high is not None:
        (directory / "memory.high").write_text(high)
    if current is not None:
        (directory / "memory.current").write_text(current)
    if stat is not None:
        (directory / "memory.stat").write_text(stat)


def fixture(files, rel):
    """(cgroup_file, cgroup_root) under a fresh temp dir; the caller owns cleanup."""
    tmp = tempfile.mkdtemp(prefix=".ak-test-memory-gate-", dir=REPO)
    root = Path(tmp) / "cgroup"
    root.mkdir()
    for relpath, content in files.items():
        write_cgroup(root, relpath, **content)
    cgroup_file = Path(tmp) / "proc_cgroup"
    cgroup_file.write_text(f"0::{rel}\n")
    return cgroup_file, root, tmp


class MemoryGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-memory-history-", dir=REPO)
        self.addCleanup(temp.cleanup)
        home = patch.object(config, "HOME", Path(temp.name))
        home.start()
        self.addCleanup(home.stop)

    def tearDown(self):
        for tmp in getattr(self, "_tmps", []):
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def make(self, files, rel):
        cgroup_file, root, tmp = fixture(files, rel)
        self._tmps = getattr(self, "_tmps", []) + [tmp]
        return cgroup_file, root

    def test_nearest_limited_cgroup_wins_over_ancestor(self):
        cgroup_file, root = self.make({
            "user@1000.service": {"high": gb(11), "current": gb(10),
                                  "stat": "anon 0\ninactive_file 0\n"},
            "user@1000.service/agentkit.slice": {"high": gb(10), "current": gb(5),
                                                 "stat": f"anon 0\ninactive_file {gb(1)}\n"},
            "user@1000.service/agentkit.slice/agentkit-run-r.scope": {"high": "max"},
        }, "/user@1000.service/agentkit.slice/agentkit-run-r.scope")
        limits = host._unit_memory_limits(cgroup_file, root)
        self.assertEqual(len(limits), 1)
        used, high, raw, name, _ = limits[0]
        self.assertEqual(name, "agentkit.slice")
        self.assertAlmostEqual(high, 10 * 1024, delta=0.01)
        self.assertAlmostEqual(raw, 5 * 1024, delta=0.01)
        self.assertAlmostEqual(used, 4 * 1024, delta=0.01)
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": limits}
        reason, _ = gate._wait_reason(readings, 3072, 8)
        self.assertIsNone(reason)

    def test_file_cache_is_not_counted(self):
        cgroup_file, root = self.make({
            "user@1000.service": {"high": gb(11), "current": gb(9.5),
                                  "stat": f"anon 0\ninactive_file {gb(5)}\n"},
        }, "/user@1000.service")
        limits = host._unit_memory_limits(cgroup_file, root)
        used, high, raw, *_ = limits[0]
        self.assertAlmostEqual(raw, 9.5 * 1024, delta=0.01)
        self.assertAlmostEqual(used, 4.5 * 1024, delta=0.01)
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": limits}
        reason, _ = gate._wait_reason(readings, 3072, 8)
        self.assertIsNone(reason)

    def test_both_file_lists_count(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": gb(11), "current": gb(9.5),
                               "stat": f"anon 0\nactive_file {gb(2)}\ninactive_file {gb(3)}\n"},
        }, "/agentkit.slice")
        limits = host._unit_memory_limits(cgroup_file, root)
        self.assertAlmostEqual(limits[0][0], 4.5 * 1024, delta=0.01)

    def test_waiting_line_shows_both_figures(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": gb(10), "current": gb(9.5),
                               "stat": f"anon 0\ninactive_file {gb(1)}\n"},
        }, "/agentkit.slice")
        limits = host._unit_memory_limits(cgroup_file, root)
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": limits}
        reason, kind = gate._wait_reason(readings, 3072, 8)
        self.assertEqual(reason, "waiting for the unit's memory · "
                                 "8.5 of 10 G in use (9.5 with cache)")
        self.assertEqual(kind, "unit memory")

    def test_truly_full_slice_still_waits(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": gb(10), "current": gb(9),
                               "stat": f"anon 0\ninactive_file {gb(0.5)}\n"},
        }, "/agentkit.slice")
        limits = host._unit_memory_limits(cgroup_file, root)
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": limits}
        state = {"run_id": "r", "run_depth": 0}
        with patch.dict(os.environ, {"AK_MAX_RUNS": "1", "AK_MIN_FREE_MB": "3072",
                                     "AK_MAX_LOAD": "8"}), \
                patch.object(gate, "slot_counts", return_value=(0, 0, [])), \
                patch.object(config, "RUNS", root.parent), \
                patch.object(gate, "frozen_runs", return_value=0), \
                patch.object(record, "process_owner", return_value={"pid": 1}), \
                patch.object(host, "host_readings", return_value=readings):
            self.assertFalse(gate.claim_slot(state, 1))
        self.assertEqual(state["slot_wait_kind"], "unit memory")
        self.assertIn("in use", state["slot_wait_reason"])
        self.assertIn("with cache", state["slot_wait_reason"])

    def test_missing_memory_stat_fails_open(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": gb(10), "current": gb(9.5)},
        }, "/agentkit.slice")
        self.assertEqual(host._unit_memory_limits(cgroup_file, root), [])
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": []}
        reason, _ = gate._wait_reason(readings, 3072, 8)
        self.assertIsNone(reason)

    def test_memory_stat_without_cache_counters_fails_open(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": gb(10), "current": gb(9.5),
                               "stat": "anon 100\nkernel 200\n"},
        }, "/agentkit.slice")
        self.assertEqual(host._unit_memory_limits(cgroup_file, root), [])

    def test_zero_high_still_gates(self):
        cgroup_file, root = self.make({
            "agentkit.slice": {"high": "0", "current": gb(1),
                               "stat": "anon 0\ninactive_file 0\n"},
        }, "/agentkit.slice")
        limits = host._unit_memory_limits(cgroup_file, root)
        self.assertEqual(len(limits), 1)
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": limits}
        reason, kind = gate._wait_reason(readings, 3072, 8)
        self.assertEqual(kind, "unit memory")
        self.assertEqual(reason, "waiting for the unit's memory · "
                                 "1 of 0 G in use (1 with cache)")
        keyed = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                 "unit_memory_current_mb": 100, "unit_memory_high_mb": 0}
        reason, kind = gate._wait_reason(keyed, 3072, 8)
        self.assertEqual(kind, "unit memory")
        legacy = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                  "unit_limits": [(100, 0)]}
        reason, kind = gate._wait_reason(legacy, 3072, 8)
        self.assertEqual(kind, "unit memory")

    def test_host_line_names_gating_cgroup(self):
        readings = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
                    "unit_limits": [(4096, 10240, 5120, "agentkit.slice")]}
        with patch.dict(os.environ, {"AK_MIN_FREE_MB": "3072", "AK_MAX_LOAD": "8"}), \
                patch.object(gate, "_heavy_held", return_value=[]), \
                patch.object(host, "host_readings", return_value=readings):
            line = gate.host_status_line()
        self.assertIn("agentkit.slice", line)
        self.assertIn("4 of 10 G in use", line)

    def test_slice_cpu_divides_by_measured_elapsed_not_requested_sleep(self):
        with tempfile.TemporaryDirectory(prefix=".ak-test-memory-gate-", dir=REPO) as temp:
            cgroup = Path(temp)
            (cgroup / "cpu.stat").write_text("usage_usec 0\n")
            def fake_sleep(delay):
                (cgroup / "cpu.stat").write_text("usage_usec 1000000\n")
            with patch.object(run.time, "sleep", side_effect=fake_sleep), \
                    patch.object(run.time, "monotonic_ns",
                                 side_effect=[100_000_000_000, 101_000_000_000]):
                self.assertAlmostEqual(host._cpu_rates([cgroup], delay=0.1)[cgroup], 1.0)


if __name__ == "__main__":
    unittest.main()
