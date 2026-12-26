"""Admission reads neither host load nor CPU pressure unless the owner pinned max_load.

A run starts whatever the host load or the runs slice's CPU pressure is; a pinned
max_load restores the old host-load check. What the runs building ran on a CPU and stood
still waiting for one is read from the runs slice's scopes, a line's lander left out, and is
unread where any scope is.
Offline: a throwaway HOME, mocked slot counts, and injected host readings or a made-up
cgroup tree. The real machine's load, pressure and cgroups are never read.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gate, host, config  # noqa: E402
from agentkit import record
from agentkit.run import RUN_CPU_WEIGHT

READINGS = {"free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000,
            "slice_cpu_pressure": 5,
            "slice_cpu_stat": {"usage_usec": 1878241940777, "nr_periods": 5378937,
                               "nr_throttled": 290683, "throttled_usec": 1831801260}}


class AdmissionSliceCpu(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-admission-slice-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # no config.toml here, so max_load is unpinned unless the test writes one
        self.stack.enter_context(patch.object(config, "HOME", self.root))
        self.stack.enter_context(patch.object(config, "RUNS", self.root / "runs"))
        config.RUNS.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {"AK_MAX_RUNS": "1",
                                                         "AK_MIN_FREE_MB": "3072"}))
        os.environ.pop("AK_MAX_LOAD", None)
        self.stack.enter_context(patch.object(record, "process_owner",
                                              return_value={"pid": 1}))

    def claim(self, readings, state=None):
        state = {"run_id": "r", "run_depth": 0, **(state or {})}
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(readings)}):
            return gate.claim_slot(state, 1), state

    def test_high_host_load_and_slice_pressure_admit(self):
        loaded = {**READINGS, "load": 41, "slice_cpu_pressure": 90}
        admitted, state = self.claim(loaded)
        self.assertTrue(admitted)
        self.assertEqual(state["state"], "running")

    def test_memory_floor_still_gates(self):
        admitted, state = self.claim({**READINGS, "free_mb": 1024,
                                      "slice_cpu_pressure": 5})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_kind"], "memory")

    def test_pinned_max_load_in_config_restores_load_check(self):
        (self.root / config.CONFIG_NAME).write_text("max_load = 8\n")
        admitted, state = self.claim({**READINGS, "load": 41,
                                      "slice_cpu_pressure": 5})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"],
                         "waiting for the host to calm · load 41, limit 8")
        self.assertEqual(state["slot_wait_kind"], "load")
        # and under the pin the slice's own pressure gates nothing
        calm = {**READINGS, "load": 1, "slice_cpu_pressure": 90}
        admitted, state = self.claim(calm)
        self.assertTrue(admitted)

    def test_pinned_max_load_in_environment_restores_load_check(self):
        with patch.dict(os.environ, {"AK_MAX_LOAD": "8"}):
            admitted, state = self.claim({**READINGS, "load": 41,
                                          "slice_cpu_pressure": 5})
        self.assertFalse(admitted)
        self.assertEqual(state["slot_wait_reason"],
                         "waiting for the host to calm · load 41, limit 8")
        self.assertEqual(state["slot_wait_kind"], "load")

    def test_pinned_zero_disables_cpu_check(self):
        with patch.dict(os.environ, {"AK_MAX_LOAD": "0"}):
            readings = {**READINGS, "load": 400, "slice_cpu_pressure": 99}
            admitted, state = self.claim(readings)
        self.assertTrue(admitted)
        self.assertEqual(state["state"], "running")

    def test_slice_pressure_reads_the_larger_of_some_avg10_and_avg60(self):
        slice_dir = self.root / "agentkit.slice"
        slice_dir.mkdir()
        (slice_dir / "cpu.pressure").write_text(
            "some avg10=24.01 avg60=32.25 avg300=41.39 total=115793455101\n"
            "full avg10=2.73 avg60=3.79 avg300=5.51 total=30965092215\n")
        self.assertEqual(host._slice_pressure(slice_dir, "cpu"), 32.25)
        (slice_dir / "cpu.pressure").unlink()
        self.assertIsNone(host._slice_pressure(slice_dir, "cpu"))
        (slice_dir / "cpu.pressure").write_text("some avg10=banana\n")
        self.assertIsNone(host._slice_pressure(slice_dir, "cpu"))

    def test_pressure_through_a_link_reads_and_an_unreadable_one_is_none(self):
        # A blocking open would wait forever for a FIFO writer.
        subprocess.run([sys.executable, __file__, "AdmissionSliceCpu.check_pressure_counters"],
                       check=True, timeout=10)

    def check_pressure_counters(self):
        for encoding in ("utf-8", "ISO-8859-1"):
            with self.subTest(encoding=encoding), \
                    patch.object(host.locale, "getpreferredencoding", return_value=encoding):
                self.check_counter_files(self.root / encoding, encoding)

    def check_counter_files(self, direct, encoding):
        linked = direct / "agentkit.slice"
        linked.mkdir(parents=True)
        pressure, stat = direct / "cpu.pressure", direct / "cpu.stat"
        body = (b"some avg10=1.00 avg60=2.00 avg300=3.00 total=7\n"
                b"full avg10=0.00 avg60=0.00 avg300=0.00 total=4\n")
        usage = b"usage_usec 12\n"
        pressure.write_bytes(body)
        stat.write_bytes(usage)
        for name in ("cpu.pressure", "cpu.stat"):
            (linked / name).symlink_to(f"../subdir/../{name}")
        # The kernel still needs subdir to resolve '..'.
        self.assertIsNone(host._slice_pressure(linked, "cpu"))
        self.assertIsNone(host._pressure_total(linked / "cpu.pressure"))
        self.assertIsNone(host._cpu_usec(linked / "cpu.pressure"))
        self.assertIsNone(host.cpu_held_usec(linked))
        (direct / "subdir").mkdir()

        def check(*, average=None, total=None, full=None, some=None, used=None, held=None):
            for group in (direct, linked):
                path = group / "cpu.pressure"
                self.assertEqual(host._slice_pressure(group, "cpu"), average, group)
                self.assertEqual(host._pressure_total(path), total, group)
                self.assertEqual(host._cpu_usec(path), full, group)
                self.assertEqual(host._cpu_usec(path, "some"), some, group)
                self.assertEqual(host._cpu_usec(group), used, group)
                self.assertEqual(host.cpu_held_usec(group), held, group)

        def verified(full, used):
            for group in (direct, linked):
                info = group.stat()
                identities = {group: (info.st_dev, info.st_ino)}
                for path, value in ((group / "cpu.pressure", full), (group, used)):
                    exact = value if group == direct else None
                    self.assertEqual(host._usec_read(path, identities=identities), (value, exact))
                    self.assertEqual(host._usec_read(path, identities={}), (value, None))

        check(average=2, total=7, full=4, some=7, used=12, held=19)
        verified(4, 12)
        self.assertIsNone(host._read_cgroup_file(None, linked / "cpu.pressure"))
        # Ordinary readings use the locale. Verified readings always require UTF-8.
        latin = encoding == "ISO-8859-1"
        pressure.write_bytes(body + b"\xff")
        if latin:
            check(average=2, total=7, full=4, some=7, used=12, held=19)
        else:
            check(used=12, held=12)
        verified(None, 12)
        pressure.unlink()
        check(used=12, held=12)
        os.mkfifo(pressure)
        check(used=12, held=12)
        verified(None, 12)

        pressure.unlink()
        pressure.write_bytes(body)
        stat.write_bytes(usage + b"\xff")
        check(average=2, total=7, full=4, some=7,
              used=12 if latin else None, held=19 if latin else None)
        verified(4, None)
        stat.unlink()
        os.mkfifo(stat)
        check(average=2, total=7, full=4, some=7)
        verified(4, None)
        for group in (direct, linked):
            self.assertIsNone(host._slice_cpu_stat(group))
            self.assertIsNone(host._slice_cpu_stat(group, priority=True))
        pressure.unlink()
        os.mkfifo(pressure)
        check()
        verified(None, None)

    def test_slice_stat_exposes_counters(self):
        slice_dir = self.root / "agentkit.slice"
        slice_dir.mkdir()
        (slice_dir / "cpu.stat").write_text(
            "usage_usec 1878241940777\nuser_usec 1337642420232\n"
            "system_usec 540599520545\nnr_periods 5378937\n"
            "nr_throttled 290683\nthrottled_usec 1831801260\n")
        self.assertEqual(host._slice_cpu_stat(slice_dir), {
            "usage_usec": 1878241940777, "user_usec": 1337642420232,
            "system_usec": 540599520545, "nr_periods": 5378937,
            "nr_throttled": 290683, "throttled_usec": 1831801260})
        (slice_dir / "cpu.stat").unlink()
        self.assertIsNone(host._slice_cpu_stat(slice_dir))

    def test_only_the_runs_building_give_their_cpu_run_and_waited_for(self):
        root = self.root / "cgroup"
        parent = root / "agentkit.slice"
        runs = parent / "agentkit-runs.slice"
        run, other = runs / "agentkit-run-fix-api.scope", runs / "agentkit-run-add-retry.scope"
        lander = runs / "agentkit-lander-acme-1.scope"

        def sample(counters, gone):
            for scope, (used, waited) in counters.items():
                (scope / "cpu.stat").write_text(f"usage_usec {used}\nuser_usec {used}\n")
                (scope / "cpu.pressure").write_text(
                    f"some avg10=0.00 avg60=0.00 avg300=0.00 total={waited}\n"
                    f"full avg10=0.00 avg60=0.00 avg300=0.00 total={waited}\n")
            if gone is not None:
                gone.unlink()

        def sums(gone=None, second=False):
            """A second apart, each run ran a core and they stood waiting 5 and 1, the lander
            ran 8; `gone` is a file unread at the first sample, or with `second` at the second."""
            shutil.rmtree(root, ignore_errors=True)
            # A run weighs RUN_CPU_WEIGHT until ak asks for idle, beside runs already idle.
            for scope, weight in ((run, 1), (other, RUN_CPU_WEIGHT), (lander, host.CPU_WEIGHT_MAX)):
                scope.mkdir(parents=True)
                (scope / "cpu.weight").write_text(f"{weight}\n")
            sample({run: (0, 0), other: (0, 0), lander: (0, 0)}, None if second else gone)
            later = {run: (1000000, 5000000), other: (1000000, 1000000), lander: (8000000, 0)}
            with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                    patch.object(host, "PROC", self.root / "no-proc"), \
                    patch.object(host.time, "sleep",
                                 side_effect=lambda _: sample(later, gone if second else None)) as sleep, \
                    patch.object(host.time, "monotonic_ns",
                                 side_effect=lambda: 101_000_000_000 if sleep.called else 100_000_000_000):
                readings = host.host_readings(cgroup_file=self.root / "no-cgroup",
                                              cgroup_root=root, slice_dir=parent, cpu_dir=runs)
            return readings["building_cpu_used"], readings["building_cpu_waited"]

        self.assertEqual(sums(), (2, 6))
        # a scope it cannot tell from a lander, or cannot read in the window, leaves no sum
        for gone, second in ((lander / "cpu.weight", False), (run / "cpu.stat", False),
                             (run / "cpu.pressure", True)):
            with self.subTest(gone.name, second=second):
                self.assertEqual(sums(gone, second), (None, None))

        # Summing microsecond deltas before dividing keeps equal multi-scope totals equal, while
        # one microsecond more wait still holds a non-head run on CPU.
        for base, elapsed_ns, wait_other, want in (
                (0, 100_000_000, 59_999, True),
                (0, 100_000_000, 60_000, False),
                (2 ** 53, 100_000_095, 59_999, True),
                (2 ** 53, 100_000_095, 60_000, False)):
            with self.subTest(base=base, elapsed_ns=elapsed_ns, wait_other=wait_other):
                shutil.rmtree(root, ignore_errors=True)
                for scope, weight in ((run, 1), (other, RUN_CPU_WEIGHT), (lander, host.CPU_WEIGHT_MAX)):
                    scope.mkdir(parents=True)
                    (scope / "cpu.weight").write_text(f"{weight}\n")
                for group in (root, parent, runs, run, other, lander):
                    (group / "cpu.stat").write_text(f"usage_usec {base}\n")
                sample({run: (base, base), other: (base, base), lander: (base, base)}, None)

                def advance(_delay, base=base, wait_other=wait_other):
                    (root / "cpu.stat").write_text(f"usage_usec {base + 99_999}\n")
                    (parent / "cpu.stat").write_text(f"usage_usec {base + 99_999}\n")
                    (runs / "cpu.stat").write_text(f"usage_usec {base + 99_999}\n")
                    sample({run: (base + 20_000, base + 40_000),
                            other: (base + 79_999, base + wait_other),
                            lander: (base, base)}, None)

                proc = self.root / "proc-equal"
                proc.mkdir(exist_ok=True)
                (proc / "meminfo").write_text("MemTotal: 16777216 kB\nMemAvailable: 8388608 kB\n")
                (proc / "loadavg").write_text("0.00 0.00 0.00 1/10 1\n")
                cgroup_file = proc / "cgroup"
                cgroup_file.write_text("0::/agentkit.slice/agentkit-runs.slice/agentkit-lander-acme-1.scope\n")
                with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                        patch.object(host, "PROC", proc), \
                        patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                        patch.object(host.time, "monotonic_ns",
                                     side_effect=lambda: 100_000_000_000 + (elapsed_ns if sleep.called else 0)), \
                        patch.object(gate.history, "recent_peak_rss_mb", return_value=None), \
                        patch.object(gate, "slot_queue", return_value=(None, None, None, None, None, None, 0)):
                    readings = host.host_readings(cgroup_file=cgroup_file, cgroup_root=root,
                                                  slice_dir=parent, cpu_dir=runs, priority=True)
                    state = {"run_id": "waiting"}
                    admitted = gate._gates_admit(state, readings, is_first=False, holders=[])
                self.assertEqual(admitted, want)
                self.assertEqual(readings["kept_cpu"], 0.0)
                if want:
                    self.assertEqual(readings["building_cpu_used"], readings["building_cpu_waited"])
                else:
                    self.assertEqual(state["slot_wait_kind"], "cpu")

    def test_host_line_names_only_the_gates(self):
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(READINGS)}):
            self.assertEqual(gate.host_status_line(),
                             "host: 8 cpus · 4 G free · "
                             "a run is admitted while ≥ 3 G free · at most 1 run at once\n"
                             "heavy suites: 2 at once (derived)")
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(READINGS),
                                     "AK_MAX_LOAD": "8"}):
            self.assertEqual(gate.host_status_line().splitlines()[0],
                             "host: 8 cpus · load 1 · 4 G free · "
                             "a run is admitted while ≥ 3 G free and load ≤ 8 · at most 1 run at once")


if __name__ == "__main__":
    unittest.main()
