"""Checks spend only the physical memory above the run admission reserve."""

from contextlib import contextmanager
from itertools import product
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, orch

SUITE, COST = "echo $AK_SHARD", (1, 500)
GROUP = {"slice_memory_used_mb": 1000, "slice_memory_high_mb": 4500}


class SharedReserve(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-shared-reserve-", dir=REPO)))
        self.enterContext(patch.object(config, "HOME", self.root))
        self.enterContext(patch.object(config, "RUNS", self.root / "runs"))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root),
                                                 "AK_CGROUP_FILE": str(self.root / "none")}))
        for key in ("AK_MAX_RUNS", "AK_MIN_FREE_MB", "AK_HOST_READINGS"):
            os.environ.pop(key, None)
        self.enterContext(patch.object(host, "memory_mb", side_effect=AssertionError("second sample")))
        self.enterContext(patch.object(gate, "suite_cost", return_value=(None, *COST)))
        self.settings = self.root / config.CONFIG_NAME

    def sample(self, total=5000, free=2130, **extra):
        os.environ["AK_HOST_READINGS"] = json.dumps(
            {"cpus": 128, "mem_total_mb": total, "free_mb": free, **extra})

    @contextmanager
    def request(self, command=SUITE, **extra):
        hold = gate._acquire_gate_turn(None, None, None, command, self.root,
                                       context={"repo": str(self.root)}, wait=False, **extra)
        try:
            yield hold
        finally:
            if hold:
                hold.release()

    def test_turns_follow_available_memory_and_pressure(self):
        hosts = ((5000, 1000), (50000, 10000), (5000, 0))
        for (total, reserve), group in product(hosts, (GROUP, {})):
            self.settings.write_text("min_free_mb = 0\n" if reserve == 0 else "")
            self.sample(total, reserve + 1130, slice_memory_pressure=0, **group)
            with self.subTest(total=total, reserve=reserve, group=group), self.request() as hold:
                self.assertEqual([cost[:2] for cost in gate._heavy_held()], [COST] * 2)
                self.assertFalse(gate.fits_whole(SUITE, self.root))
                self.sample(total, reserve + 130, **group)
                with self.request() as second:
                    self.assertIsNone(second)
                for pressure, more in ((11, 0), (10, 3)):
                    self.sample(total, reserve + 1500, slice_memory_pressure=pressure, **group)
                    self.assertEqual(gate.places(*COST), more)
                    added, _ = hold.more(hold.slots, 0, COST)
                    hold.slots += added
                    self.assertEqual(len(gate._heavy_held()), 2 + more)

    def test_at_rest_whole_fits_once_even_when_holders_have_yet_to_use_memory(self):
        for total, pieces in ((5000, 8), (50000, 80)):
            for group in ({}, {"slice_memory_used_mb": 0, "slice_memory_high_mb": total}):
                with self.subTest(total=total, group=group):
                    self.sample(total, total - 1, **group)
                    self.assertFalse(gate.fits_whole(SUITE, self.root))
                    self.sample(total, total, **group)
                    self.assertTrue(gate.fits_whole(SUITE, self.root))
                    with self.request() as hold, self.request() as second:
                        self.assertEqual(len(hold.slots), pieces)
                        self.assertIsNone(second)
                        self.assertEqual(gate.places(1, 250), 0)

    def test_reserve_once_on_host_and_independent_group_limits(self):
        self.sample(free=5000, **GROUP)
        self.assertEqual(gate.places(*COST), 7)
        for limits, places in (({"unit_limits": [[500, 3000]]}, 5),
                               ({"unit_memory_max_headroom_mb": 2000}, 4),
                               ({"check_cpu_limit": 3}, 3)):
            self.sample(free=5000, **GROUP, **limits)
            self.assertEqual(gate.places(*COST), places)
        self.sample(free=None, **GROUP)
        self.assertEqual(gate.places(*COST), 7)
        self.sample(free=None, slice_memory_used_mb=0, slice_memory_high_mb=6000)
        self.assertEqual(gate.places(*COST), 8)

    def test_real_cgroup_respects_physical_reserve_and_shared_ceilings(self):
        membership = self.root / "cgroup"
        os.environ.update(AK_CGROUP_FILE=str(membership), AK_CGROUP_ROOT=str(self.root))
        for name, value in (("PROC", self.root), ("cpu_count", lambda: 16),
                            ("_cpu_rates", lambda *_: {}), ("kept_cpu", lambda *_: None),
                            ("_check_cpu_limit", lambda *_: None)):
            self.enterContext(patch.object(host, name, value))

        def limit(group, file, mb):
            (group / file).write_text(str(mb * 1024**2))
            (group / "memory.current").write_text("0")
            (group / "memory.stat").write_text("inactive_file 0\n")

        for file, shared in product(("memory.high", "memory.max"), (True, False)):
            main = self.root / f"{file}-{shared}"
            runs = main / "runs.slice"
            first, second = runs / "acme.scope", runs / "widget.scope"
            for scope in (first, second):
                scope.mkdir(parents=True)
                limit(scope, file, 2000)
            limit(main, "memory.max", 4500)
            if shared:
                limit(runs, file, 2000)
            membership.write_text(f"0::/{first.relative_to(self.root)}\n")
            with self.subTest(file=file, shared=shared), \
                    patch.object(orch, "slice_cgroup", return_value=main), \
                    patch.object(orch, "run_slice_cgroup", return_value=runs):
                (self.root / "meminfo").write_text("MemTotal: 5120000 kB\nMemAvailable: 2181120 kB\n")
                with self.request() as tight:
                    self.assertEqual(len(tight.slots), 2)
                    self.assertFalse(gate.fits_whole(SUITE, self.root))
                (self.root / "meminfo").write_text("MemTotal: 5120000 kB\nMemAvailable: 5120000 kB\n")
                with self.request() as hold:
                    self.assertEqual(len(hold.slots), 4)
                    self.assertEqual(hold.more(hold.slots, 0, COST)[0], [])
                    self.assertEqual(gate.places(*COST), 0)
                    membership.write_text(f"0::/{second.relative_to(self.root)}\n")
                    self.assertEqual(gate.fits_whole(SUITE, self.root), not shared)
                    with self.request() as sibling:
                        self.assertEqual(len(sibling.slots) if sibling else 0, 0 if shared else 4)
                        self.assertEqual(gate.places(*COST), 0)

    def test_memory_and_pressure_changes_during_cpu_sampling(self):
        main = self.root / "ak.slice"
        runs, scope = main / "runs.slice", main / "runs.slice/check.scope"
        scope.mkdir(parents=True)
        membership = self.root / "cgroup"
        for path, text in ((membership, "0::/ak.slice/runs.slice/check.scope\n"),
                           (main / "memory.max", str(4500 * 1024**2)),
                           (main / "memory.current", "0"), (runs / "cpu.stat", "usage_usec 0\n"),
                           (scope / "cpu.weight", "10000\n")):
            path.write_text(text)
        os.environ.update(AK_CGROUP_FILE=str(membership), AK_CGROUP_ROOT=str(self.root))
        def set_mem(free, pressure):
            (self.root / "meminfo").write_text(f"MemTotal: 5120000 kB\nMemAvailable: {free * 1024} kB\n")
            (main / "memory.pressure").write_text(
                f"some avg10={pressure}.00 avg60={pressure}.00 avg300=0.00 total=0\n")
        for obj, name, value in ((host, "PROC", self.root), (host, "cpu_count", lambda: 16),
                                 (host, "_check_cpu_limit", lambda *_: None),
                                 (orch, "slice_cgroup", lambda: main),
                                 (orch, "run_slice_cgroup", lambda: runs)):
            self.enterContext(patch.object(obj, name, value))
        for (free, pressure, want), window in product(((2130, 0, 2), (5000, 11, 1)), (1, 2)):
            set_mem(5000, 0)
            seen = []
            with self.subTest(free=free, pressure=pressure, window=window), patch.object(
                    host.time, "sleep", lambda _, w=window, f=free, p=pressure, s=seen: (
                        s.append(None), set_mem(f, p) if len(s) == w else None)):
                with self.request() as hold:
                    self.assertEqual(len(hold.slots), want)
                if window == 1:
                    set_mem(5000, 0)
                    seen.clear()
                    self.assertFalse(gate.fits_whole(SUITE, self.root))

    def test_explicit_reserve_even_without_total_and_config_mid_edit(self):
        self.assertEqual(config.min_free_mb(0), 3072)
        self.assertEqual(gate.resource_limits({"free_mb": 2130})[0], 3072)
        for total in (None, 0):
            self.sample(total)
            self.assertEqual(gate.places(*COST), 4)
        self.settings.write_text("min_free_mb = 600\n")
        for total in (None, 5000):
            self.sample(total, **GROUP)
            self.assertEqual(gate.places(*COST), 3)
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": "0"}):
                self.assertEqual(gate.places(*COST), 4)
            with patch.dict(os.environ, {"AK_MIN_FREE_MB": "1500"}):
                self.assertEqual(gate.places(*COST), 1)
        self.settings.write_text("min_free_mb = ")
        self.sample(free=5000, **GROUP, unit_memory_max_headroom_mb=1000)
        self.assertEqual(gate.places(*COST), 2)

    def test_first_turn_progress_and_pinned_ordinary_suites(self):
        self.sample(**GROUP)
        self.assertEqual(gate.whole_checks_that_fit(), 2)
        self.sample(slice_memory_pressure=11)
        self.assertEqual(gate.places(*COST), 0)
        self.assertFalse(gate.fits_whole(SUITE, self.root))
        with self.request() as hold:
            self.assertEqual(len(hold.slots), 1)
            with self.request("true") as second:
                self.assertIsNone(second)
            self.settings.write_text("max_gates = 2\n")
            with self.request("true") as second, self.request("true") as third:
                self.assertIsNotNone(second)
                self.assertIsNone(third)
            self.settings.write_text("max_gates = 0\n")
            uncapped = gate._acquire_gate_turn(
                None, None, None, "true", self.root, context={"repo": str(self.root)},
                wait=True, until=lambda _: self.fail("max_gates = 0 waited"))
            self.assertIsNone(uncapped)


if __name__ == "__main__":
    unittest.main()
