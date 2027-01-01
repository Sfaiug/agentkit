"""Checks share the CPU where they run. Launch forecasts follow the placement of the next run.
Offline: temporary HOME/RUNS/STATE, AK_CGROUP_ROOT, fake /proc, mocked cpu_count/affinity."""

from collections import Counter
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, idle_cpu, orch, record, worker  # noqa: E402
from fixtures.akbin import Home, Manager  # noqa: E402

SUITE, COST = "echo $AK_SHARD", (0.5, 410)
REAL_AFFINITY = getattr(os, "sched_getaffinity", None)


class CpuPlacement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-check-cpu-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cgroups, self.proc, self.repo, self.run_dir = (
            self.root / p for p in ("cgroups", "proc", "repo", "runs/r1"))
        for directory in (self.proc, self.repo, self.run_dir):
            directory.mkdir(parents=True)
        (self.run_dir / "run.json").write_text(json.dumps({"repo": str(self.repo)}))
        self.membership, uid = self.root / "cgroup", os.getuid()
        self.worker_rel = (f"/user.slice/user-{uid}.slice/user@{uid}.service"
                           "/agentkit.slice/agentkit-runs.slice/worker.scope")
        self.membership.write_text(f"0::{self.worker_rel}\n")
        stack = ExitStack()
        self.addCleanup(stack.close)
        env = {k: v for k, v in os.environ.items() if k not in (
            "AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS", worker.RUN_MARKER)}
        env.update(HOME=str(self.root / "home"), AK_CGROUP_ROOT=str(self.cgroups),
                   AK_CGROUP_FILE=str(self.membership), **{orch.SOCKET_ENV: orch.SOCKET})
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        for name in ("HOME", "RUNS", "STATE"):
            path = self.root / name.lower()
            path.mkdir(parents=True, exist_ok=True)
            stack.enter_context(patch.object(config, name, path))
        for target, attr, val in ((host, "PROC", self.proc), (os, "cpu_count", lambda: 8),
                                  (os, "sched_getaffinity", lambda _p=0: {0, 1}),
                                  (gate, "suite_cost", lambda *_: (self.root / "suite.json", *COST))):
            stack.enter_context(patch.object(target, attr, val))
        self.slice_dir, self.runs_dir = orch.slice_cgroup(), orch.run_slice_cgroup()
        self.worker_dir, self.sibling_dir = self.runs_dir / "worker.scope", self.runs_dir / "sibling.scope"
        for directory in (self.worker_dir, self.sibling_dir):
            directory.mkdir(parents=True)
        self.set_host()

    def set_host(self, load=0.0, *, mem=True):
        self.write(self.proc, "meminfo", "MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n" if mem else None)
        self.write(self.proc, "loadavg", f"{load:.2f} 0.00 0.00 1/100 1\n" if load is not None else None)

    def write(self, directory, name, text):
        path = directory / name
        path.unlink(missing_ok=True)    # a file cut short and written again is flushed as it closes
        if text is not None:
            path.write_text(text)

    @contextmanager
    def clock(self, usage, change=lambda: None):
        now = 0
        for group in usage:
            self.write(group, "cpu.stat", "usage_usec 1000000\n")

        def advance(delay):
            nonlocal now
            now += 1_000_000_000
            for group, cores in usage.items():
                self.write(group, "cpu.stat", f"usage_usec {1000000 + round(cores * now / 1000)}\n")
            change()

        with patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                patch.object(host.time, "monotonic_ns", lambda: now), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("fork")):
            yield sleep

    def background(self, usage, change, **kw):
        with self.clock(usage, change) as sleep:
            readings = host.host_readings(check=True, all_limits=True, **kw)
        sleep.assert_called_once_with(kw.get("pressure_window", 0.1))
        return readings

    def derived(self, readings=None, *, running=0, unit=True, others=()):
        return gate.derived_heavy_limit(readings, running=running, job_cpus=COST[0],
                                        job_mem_mb=COST[1], unit=unit, others=others)

    @contextmanager
    def hold(self, *, marked=True):
        run_dir, ctx = (self.run_dir, None) if marked else (
            None, {"repo": str(self.repo), "landing": True, "run_id": "lander"})
        with patch.dict(os.environ, {worker.RUN_MARKER: str(self.run_dir)} if marked else {}):
            if not marked:
                os.environ.pop(worker.RUN_MARKER, None)
            held = gate._acquire_gate_turn(run_dir, self.root / "gate.log", None,
                                           SUITE, self.repo, context=ctx, wait=False)
        self.assertIsNotNone(held)
        try:
            yield held
        finally:
            held.release()

    @contextmanager
    def others(self, count, cost=COST):
        held, start = [], gate._heavy_max_existing() + 1
        with gate._place_costs():
            for idx in range(start, start + count):
                fh = gate.gate_lock(self.repo, idx).open("a")
                fcntl.flock(fh, fcntl.LOCK_EX)
                if cost is not None:
                    gate._say_cost(fh, cost)
                held.append(fh)
        try:
            yield
        finally:
            for fh in held:
                fh.close()


class IdleCpu(CpuPlacement):
    def setUp(self):
        super().setUp()
        self.affinity = self.enterContext(patch.object(os, "sched_getaffinity", return_value=set(range(8))))
        self.group = self.slice_dir / "chosen-123-0123456789abcdef01234567"
        self.group.mkdir()
        self.write(self.group, "cpu.idle", "1\n")
        self.usage = {self.cgroups: 3, self.slice_dir.parent: 2.5, self.slice_dir: 2,
                      self.runs_dir: 1.25, self.worker_dir: 0.5, self.group: 0.25}

    def measure(self, change=lambda: None):
        with self.clock(self.usage, change):
            return idle_cpu.measure(self.runs_dir, self.group)

    def test_an_idle_piece_starts_on_no_limit_it_cannot_read(self):
        def fits():
            child = os.fork()    # closing a probe here would drop our own record lock
            if not child:
                try:
                    with self.clock(self.usage):
                        looks = (gate.idle_piece_fits(*COST, 0, self.group),
                                 gate._piece_fits(*COST, None, group=self.group, strict=True))
                    os._exit(int(looks[0]) if looks[0] == looks[1] else 3)    # the last one is as sure
                finally:
                    os._exit(2)
            return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])

        def denied(name, real):
            def read(path, *args, **kw):
                if path == name:
                    raise PermissionError(name)
                return real(path, *args, **kw)
            return read

        self.write(self.proc, "stat", "procs_running 3\n")
        with self.others(1, (8, 500)):
            os.utime(gate.gate_lock(None, 0), (1, 1))
            self.assertEqual(fits(), 1)    # nothing sets a limit
            for group in (self.group, self.slice_dir, self.worker_dir):
                self.write(group, "memory.current", str(100 << 20))
                self.write(group, "memory.stat", "inactive_file 0\n")
                for name in ("memory.high", "memory.max"):
                    with self.subTest(group=group.name, name=name):
                        self.write(group, name, str(4096 << 20))
                        self.assertEqual(fits(), 1)
                        with patch.object(Path, "read_text", denied(group / name, Path.read_text)):
                            self.assertEqual(fits(), 0)
                        (group / name).unlink()
            for high, cap in ((4096, 200), (200, 4096)):    # the lower one leaves no room
                self.write(self.group, "memory.high", str(high << 20))
                self.write(self.group, "memory.max", str(cap << 20))
                self.assertEqual(fits(), 0)
            for name in ("memory.high", "memory.max"):
                (self.group / name).unlink()
            self.write(self.slice_dir, "memory.pressure", "some avg10=25.00 avg60=20.00 avg300=9.00 total=1\n")
            self.assertEqual(fits(), 0)
            self.write(self.slice_dir, "memory.pressure", "some avg10=0.00 avg60=0.00 avg300=0.00 total=1\n")
            self.assertEqual(fits(), 1)
            self.write(self.slice_dir, "memory.pressure", "unread\n")
            self.assertEqual(fits(), 0)
            (self.slice_dir / "memory.pressure").unlink()
            self.write(self.proc, "stat", "unread\n")
            self.assertEqual(fits(), 0)
            self.write(self.proc, "stat", "procs_running 3\n")
            settings = config.HOME / config.CONFIG_NAME
            settings.write_text("min_free_mb = 1\n")
            self.assertEqual(fits(), 1)
            settings.unlink()
            settings.symlink_to("gone")
            self.assertEqual(fits(), 0)

    def test_one_interval_pairs_each_limit_with_its_own_use(self):
        self.write(self.group, "cpuset.cpus.effective", "0-7\n")
        self.write(self.worker_dir, "cpu.max", "max 100000\n")
        with self.clock(self.usage) as sleep:
            self.assertEqual(idle_cpu.measure(self.runs_dir, self.group), (5, 1.25))
        sleep.assert_called_once_with(0.1)
        for path, quota, spare in ((self.cgroups, 700000, 4), (self.slice_dir.parent, 550000, 3),
                                   (self.slice_dir, 400000, 2), (self.runs_dir, 225000, 1),
                                   (self.worker_dir, 100000, 0.5), (self.group, 50000, 0.25),
                                   (self.group, 20000, 0)):
            self.write(path, "cpu.max", f"{quota} 100000\n")
            self.assertEqual(self.measure(), (spare, 1.25), path)

    def test_requires_counted_processors_and_readable_stable_ceilings(self):
        # Nothing here writes tick counts, so a restricted mask has none to go by.
        for mask in ({0, 1}, set()):
            self.affinity.return_value = mask
            self.assertIsNone(self.measure())
        self.affinity.side_effect = PermissionError
        self.assertIsNone(self.measure())
        self.affinity.side_effect = None
        self.affinity.return_value = set(range(8))
        for path, name, text in ((self.slice_dir.parent, "cpuset.cpus.effective", "0-6"),
                                 (self.group, "cpuset.cpus.effective", "1-8"),
                                 (self.worker_dir, "cpu.max", "max 0"),
                                 (self.runs_dir, "cpu.max", "0 100000")):
            self.write(path, name, text)
            self.assertIsNone(self.measure(), path)
            self.write(path, name, None)
        self.assertIsNone(self.measure(lambda: self.write(self.group, "cpu.max", "50000 100000")))
        self.write(self.worker_dir, "cpu.max", "50000 100000")
        self.assertIsNone(self.measure(lambda: self.write(self.worker_dir, "cpu.stat", None)))

    def test_unreadable_existing_ceiling_is_never_an_absent_controller(self):
        read = host._read_cgroup_file
        for name, value in (("cpu.max", "50000 100000"), ("cpuset.cpus.effective", "0-7")):
            self.write(self.group, name, value)
            for failed in (1, 2):
                calls = []

                def transient(fd, file):
                    if file == name:
                        calls.append(file)
                        if len(calls) == failed:
                            return None
                    return read(fd, file)

                with patch.object(host, "_read_cgroup_file", transient):
                    self.assertIsNone(self.measure())
                self.assertEqual(len(calls), failed)
            self.write(self.group, name, None)

    def test_only_direct_steady_groups_and_counters(self):
        for path in (self.cgroups, self.runs_dir, self.group):
            for value in (None, "usage_usec 0\n", "usage_usec 2000000.0\n"):
                self.assertIsNone(self.measure(lambda: self.write(path, "cpu.stat", value)))
        alias = self.slice_dir / "alias"
        alias.symlink_to(self.group)
        with self.clock(self.usage):
            self.assertIsNone(idle_cpu.measure(self.runs_dir, alias))
            self.assertIsNone(idle_cpu.measure(self.runs_dir, self.group, cgroup_file=self.root / "missing"))
        with host.pinned_cgroup():
            moved = self.worker_rel.replace("worker", "sibling")
            self.assertIsNone(self.measure(lambda: self.membership.write_text(f"0::{moved}\n")))

    def test_promotion_move_or_replacement_during_last_ceiling_read(self):
        self.write(self.worker_dir, "cpu.max", "max 100000")
        read = host._read_cgroup_file

        def finish(fd, name):
            text = read(fd, name)
            if name == "cpu.max" and sleep.called:
                change()
            return text

        def replace():
            shutil.rmtree(self.group)
            self.group.mkdir()
            self.write(self.group, "cpu.idle", "1")
            self.write(self.group, "cpu.stat", "usage_usec 1250000\n")

        for change in (lambda: self.write(self.group, "cpu.idle", "0"),
                       lambda: self.membership.write_text("0::/other.scope\n"), replace):
            self.write(self.group, "cpu.idle", "1")
            self.membership.write_text(f"0::{self.worker_rel}\n")
            with self.clock(self.usage) as sleep, patch.object(host, "_read_cgroup_file", finish):
                self.assertIsNone(idle_cpu.measure(self.runs_dir, self.group))

    def _write_stat(self, rows):
        self.write(self.proc, "stat", "\n".join(rows) + "\n")

    def _stat_rows(self, deltas=None, *, base=100):
        rows = []
        for cpu in range(8):
            fields = [base, 0, base, base, 0, 0, 0, 0, 0, 0]
            step = () if deltas is None else (deltas[cpu] if cpu < len(deltas) else (0, 0, 0, 100))
            for index, delta in enumerate(step):
                fields[index] += delta
            rows.append(f"cpu{cpu} " + " ".join(map(str, fields)))
        return rows

    def test_restricted_affinity_and_cpusets_count_idle_ticks_on_eligible_cpus(self):
        one_idle = [(100, 0, 0, 0), (0, 0, 0, 100)]
        for use_cpuset in (False, True):
            self.affinity.return_value = set(range(8)) if use_cpuset else {0, 1}
            self.write(self.group, "cpuset.cpus.effective", "0-1\n" if use_cpuset else None)
            self._write_stat(self._stat_rows())
            with self.clock(self.usage, lambda: self._write_stat(self._stat_rows(one_idle))) as sleep:
                self.assertEqual(idle_cpu.measure(self.runs_dir, self.group), (1.0, 1.25))
            sleep.assert_called_once_with(0.1)
        # Intersect affinity and every effective cpuset along both paths, keeping fractions.
        self.affinity.return_value = {0, 1, 2, 3}
        self.write(self.slice_dir.parent, "cpuset.cpus.effective", "1-5\n")
        self.write(self.runs_dir, "cpuset.cpus.effective", "0-2\n")
        self.write(self.group, "cpuset.cpus.effective", "1-4\n")
        fractional = [(0, 0, 0, 100), (75, 0, 0, 25), (50, 0, 0, 50), (0, 0, 0, 100)]
        self._write_stat(self._stat_rows())
        self.assertEqual(self.measure(lambda: self._write_stat(self._stat_rows(fractional))), (0.75, 1.25))
        # Disjoint affinity and cpuset, or oversized cpuset, never invents capacity.
        for bad_set in ("5-6\n", "0-8\n", "0-99999999999\n"):
            self.write(self.group, "cpuset.cpus.effective", bad_set)
            self._write_stat(self._stat_rows())
            self.assertIsNone(self.measure(lambda: self._write_stat(self._stat_rows(fractional))), bad_set)
        # Tighter of host raw spare, cgroup cap spare, and eligible idle; guest ticks excluded.
        for path in (self.slice_dir.parent, self.runs_dir, self.group):
            self.write(path, "cpuset.cpus.effective", None)
        self.affinity.return_value = {0, 1}
        with patch.dict(self.usage, {self.cgroups: 7.5}):
            self._write_stat(self._stat_rows())
            self.assertEqual(self.measure(lambda: self._write_stat(self._stat_rows(one_idle))), (0.5, 1.25))
        self.write(self.group, "cpu.max", "50000 100000\n")
        self._write_stat(self._stat_rows())
        self.assertEqual(self.measure(lambda: self._write_stat(self._stat_rows(one_idle))), (0.25, 1.25))
        self.write(self.group, "cpu.max", None)
        both_busy = [(100, 0, 0, 0), (100, 0, 0, 0)]
        self._write_stat(self._stat_rows())
        self.assertEqual(self.measure(lambda: self._write_stat(self._stat_rows(both_busy))), (0.0, 1.25))
        with_guest = [(100, 0, 0, 0), (50, 10, 0, 40, 0, 0, 0, 0, 50, 10)]
        self._write_stat(self._stat_rows())
        self.assertEqual(self.measure(lambda: self._write_stat(self._stat_rows(with_guest))), (0.4, 1.25))
        # Unrestricted host ignores /proc/stat altogether.
        self.affinity.return_value = set(range(8))
        self.write(self.group, "cpuset.cpus.effective", "0-7\n")
        self.write(self.proc, "stat", "cpu0 bogus\n")
        self.assertEqual(self.measure(), (5, 1.25))

    def test_restricted_faults_and_changes_never_invent_capacity(self):
        one_idle = [(100, 0, 0, 0), (0, 0, 0, 100)]
        base_rows = self._stat_rows()
        good_after = self._stat_rows(one_idle)
        steady, good = base_rows[1], good_after[1]
        faults = {    # processor 1's rows at the end; `starts` has its row at the start where it differs
            "missing": [],
            "short": ["cpu1 100 0 100 200 0"],
            "truncated": ["cpu1 100 0 100 200 0 0 0 0"],
            "duplicate": [good, good],
            "duplicate_short": ["cpu1 100", good],
            "leading_space": [" " + good],
            "leading_zero": [good.replace("cpu1", "cpu01")],
            "nul": [good + "\0"],
            "non_digit": ["cpu1 ? 0 100 200 0 0 0 0 0 0"],
            "negative": ["cpu1 100 0 100 200 0 0 0 0 0 -1"],
            "u64_overflow": [f"cpu1 100 0 100 {1 << 64} 0 0 0 0 0 0"],
            "reset_same_sum": ["cpu1 90 0 110 200 0 0 0 0 0 0"],
            "reset_guest": [good],
            "zero_delta": [steady],
        }
        starts = {"short": "cpu1 100 0 100 100 0",
                  "negative": "cpu1 100 0 100 100 0 0 0 0 0 -1",
                  "reset_guest": "cpu1 100 0 100 100 0 0 0 0 50 0"}
        for use_cpuset in (False, True):
            self.affinity.return_value = set(range(8)) if use_cpuset else {0, 1}
            self.write(self.group, "cpuset.cpus.effective", "0-1\n" if use_cpuset else None)
            for name, rows in faults.items():
                self._write_stat([base_rows[0], starts.get(name, steady), *base_rows[2:]])
                bad_after = [good_after[0], *rows, *good_after[2:]]
                self.assertIsNone(self.measure(lambda r=bad_after: self._write_stat(r)), (use_cpuset, name))
        # Read error on either endpoint, or changing affinity, cpuset, idle bit or membership.
        self.affinity.return_value = {0, 1}
        self.write(self.group, "cpuset.cpus.effective", None)
        read = Path.read_text
        for fail_on in (1, 2):
            calls = []

            def fail_stat(path, *args, **kw):
                if path == self.proc / "stat":
                    calls.append(path)
                    if len(calls) == fail_on:
                        raise OSError("stat failed")
                return read(path, *args, **kw)

            self._write_stat(base_rows)
            with patch.object(Path, "read_text", fail_stat):
                self.assertIsNone(self.measure(lambda: self._write_stat(good_after)))
        for mutate in (
                lambda: setattr(self.affinity, "return_value", {0, 2}),
                lambda: setattr(self.affinity, "side_effect", PermissionError),
                lambda: self.write(self.group, "cpuset.cpus.effective", "0-2\n"),
                lambda: self.write(self.group, "cpu.idle", "0\n"),
                lambda: self.membership.write_text("0::/other.scope\n")):
            self.affinity.side_effect = None
            self.affinity.return_value = {0, 1}
            self.write(self.group, "cpuset.cpus.effective", "0-1\n")
            self.write(self.group, "cpu.idle", "1\n")
            self.membership.write_text(f"0::{self.worker_rel}\n")
            self._write_stat(base_rows)
            self.assertIsNone(self.measure(lambda m=mutate: (self._write_stat(good_after), m())))


class CheckCpuCeiling(CpuPlacement):
    def test_background_pairs_each_final_ceiling_with_its_own_use(self):
        service = self.slice_dir.parent
        self.write(self.slice_dir, "cpu.max", "300000 100000\n")
        self.write(self.runs_dir, "cpu.max", "200000 100000\n")
        self.write(self.worker_dir, "cpu.max", "150000 100000\n")

        def change():
            self.write(service, "cpuset.cpus.effective", "0-3\n")
            self.write(self.runs_dir, "cpu.max", "125000 100000\n")
            self.write(self.worker_dir, "cpu.max", "50000 100000\n")

        usage = {self.cgroups: 6, service: 3.75, self.slice_dir: 2.75,
                 self.runs_dir: 1, self.worker_dir: 0.25}
        r = self.background(usage, change, slice_dir=self.slice_dir, cpu_dir=self.runs_dir)
        self.assertCountEqual(r["cpu_groups"], [(8, 6), (4, 3.75), (3, 2.75), (1.25, 1), (0.5, 0.25)])
        self.assertEqual((r["slice_cpu_quota"], r["check_cpu_limit"]), (1.25, 0.5))

    def test_background_follows_moved_caller_and_runs_limits(self):
        self.write(self.worker_dir, "cpu.max", "50000 100000\n")
        self.write(self.runs_dir, "cpu.max", "100000 100000\n")

        def change():
            self.membership.write_text("0::/other.scope\n")
            other = self.cgroups / "other.scope"
            other.mkdir()
            self.write(other, "cpu.max", "75000 100000\n")
            self.write(other, "cpu.stat", "usage_usec 1000000\n")
            self.write(self.runs_dir, "cpu.max", None)
            self.write(self.slice_dir, "cpuset.cpus.effective", "1,3-4\n")

        usage = {self.cgroups: 5, self.slice_dir: 2, self.runs_dir: 1, self.worker_dir: 0}
        r = self.background(usage, change, slice_dir=self.slice_dir, cpu_dir=self.runs_dir,
                            pressure_window=0.25)
        self.assertCountEqual(r["cpu_groups"], [(8, 5), (3, 2), (0.75, None)])
        self.assertEqual((r["slice_cpu_quota"], r["check_cpu_limit"]), (3, 0.75))

    def test_background_keeps_rates_of_sampled_groups_the_walk_missed(self):
        # The caller moves into a sibling the building's sum already samples.
        for scope in (self.worker_dir, self.sibling_dir):
            self.write(scope, "cpu.weight", f"{host.CPU_WEIGHT_MAX - 1}\n")   # just yields
        self.write(self.sibling_dir, "cpu.max", "50000 100000\n")
        moved = f"0::{self.worker_rel.replace('worker', 'sibling')}\n"
        r = self.background({self.sibling_dir: 0.25}, lambda: self.membership.write_text(moved),
                            slice_dir=self.slice_dir, cpu_dir=self.runs_dir)
        self.assertEqual(r["check_cpu_limit"], 0.5)
        self.assertIn((0.5, 0.25), r["cpu_groups"])
        # The runs slice is made, as at a first launch, then made again, each after the walk
        # and before its counter's first read.
        shutil.rmtree(self.runs_dir)
        walk = host._cpu_identities

        def made(*args):
            identities = walk(*args)
            if self.runs_dir.exists():
                self.runs_dir.rename(self.root / "retired.slice")
            self.runs_dir.mkdir()
            self.write(self.runs_dir, "cpu.max", "50000 100000\n")
            self.write(self.runs_dir, "cpu.stat", "usage_usec 1000000\n")
            return identities

        for _ in range(2):
            with patch.object(host, "_cpu_identities", made):
                r = self.background({}, lambda: self.write(self.runs_dir, "cpu.stat", "usage_usec 1250000\n"),
                                    slice_dir=self.slice_dir, cpu_dir=self.runs_dir)
            self.assertEqual((r["slice_cpu_used"], r["slice_cpu_quota"]), (0.25, 0.5))
            self.assertIn((0.5, 0.25), r["cpu_groups"])

    def test_background_only_steady_counters_count_even_at_zero_load(self):
        self.write(self.slice_dir, "cpu.max", "300000 100000\n")
        self.write(self.runs_dir, "cpu.max", "200000 100000\n")
        self.write(self.worker_dir, "cpuset.cpus.effective", "0\n")

        def change():
            self.write(self.cgroups, "cpu.stat", None)
            self.write(self.slice_dir, "cpu.stat", "usage_usec 0\n")
            self.write(self.runs_dir, "cpu.stat", "usage_usec 1000000.0\n")

        usage = {self.cgroups: 2, self.slice_dir: 1, self.runs_dir: 0, self.worker_dir: 0}
        r = self.background(usage, change)
        self.assertCountEqual(r["cpu_groups"], [(8, None), (3, None), (2, None), (1, 0)])

    def test_background_replacement_after_last_counter_has_no_rate(self):
        self.write(self.cgroups, "cpu.max", "400000 100000\n")
        self.write(self.slice_dir, "cpu.max", "250000 100000\n")
        self.write(self.slice_dir, "cpuset.cpus.effective", "2-4\n")
        (self.runs_dir / "cpu.max").symlink_to(self.slice_dir / "cpu.max")

        def finish(paths, *_):
            rates = host._Rates.fromkeys(paths, 1.0)
            rates.steady = set(paths)
            self.worker_dir.rename(self.root / "old")
            self.worker_dir.mkdir()
            self.write(self.worker_dir, "cpu.max", "50000 100000\n")
            return rates

        with patch.object(host, "_cpu_rates", side_effect=finish):
            r = host.host_readings(check=True, all_limits=True, slice_dir=self.slice_dir,
                                   cpu_dir=self.runs_dir)
        self.assertCountEqual(r["cpu_groups"], [(8, 1), (4, 1), (2.5, 1), (3, 1), (0.5, None)])

    def test_background_renamed_caller_shares_one_quota_with_direct_slice(self):
        renamed = self.cgroups / "new.scope"
        sample, read = host._cpu_rates, host._read_cgroup_file

        def finish(*args, **kw):
            rates = sample(*args, **kw)
            self.worker_dir.rename(renamed)
            self.membership.write_text("0::/new.scope\n")
            self.write(renamed, "cpu.max", "50000 100000\n")
            return rates

        def change_after_read(fd, name):
            text = read(fd, name)
            if name == "cpu.max" and text:
                self.write(renamed, name, "100000 100000\n")
            return text

        with patch.object(host, "_cpu_rates", finish), patch.object(host, "_read_cgroup_file", change_after_read):
            r = self.background({self.worker_dir: 0.25}, lambda: None, cpu_dir=Path(os.path.relpath(renamed)))
        self.assertCountEqual(r["cpu_groups"], [(8, None), (0.5, 0.25)])
        self.assertEqual((r["check_cpu_limit"], r["slice_cpu_quota"]), (0.5, 0.5))

    def test_background_stop_during_sampling_propagates(self):
        with patch.object(host, "_cpu_rates", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            host.host_readings(check=True, all_limits=True)

    def test_affinity_cgroup_path_changing_limits_and_run_marker(self):
        # 8-core host with 2-CPU affinity takes 4 half-core turns (not 16), with and without marker.
        for marked in (True, False):
            with self.subTest(marked=marked), \
                    patch.dict(os.environ, {worker.RUN_MARKER: str(self.run_dir)} if marked else {}):
                if not marked:
                    os.environ.pop(worker.RUN_MARKER, None)
                self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo), self.derived()),
                                 (4, True, 4))
                with self.hold(marked=marked) as held:
                    self.assertEqual((len(held.slots), held.more(held.slots, 0, COST)[0],
                                      held.more(held.slots, 1, COST)[0]), (4, [], []))
        # Narrower 1.5-core cgroup cap under 6 shared cores takes 3 (not 12) and updates live.
        self.write(self.runs_dir, "cpu.max", "600000 100000\n")
        self.write(self.worker_dir, "cpu.max", "150000 100000\n")
        readings = gate._run_readings(check=True)
        self.assertEqual((readings["slice_cpu_quota"], readings["check_cpu_limit"],
                          gate.places(*COST), self.derived()), (6.0, 1.5, 3, 3))
        with self.hold(marked=False) as held:
            self.assertEqual((len(held.slots), held.more(held.slots, 0, COST)[0]), (3, []))
            self.write(self.worker_dir, "cpu.max", "200000 100000\n")
            held.slots += (added := held.more(held.slots, 0, COST)[0])
            self.assertEqual((len(added), held.more(held.slots, 0, COST)[0]), (1, []))
            self.write(self.worker_dir, "cpu.max", "150000 100000\n")
            self.assertEqual(held.more(held.slots, 0, COST)[0], [])
        # Smaller cpuset.cpus.effective caps with full affinity; full-host mask does not cap.
        self.write(self.worker_dir, "cpu.max", "max 100000\n")
        with patch.object(os, "sched_getaffinity", return_value=set(range(8))):
            for mask, expected in (("0,2\n", 4), ("0-7\n", 12)):
                self.write(self.worker_dir, "cpuset.cpus.effective", mask)
                self.assertEqual(self.derived(), expected)

    def test_fits_whole_other_holders_unknown_costs_outside_minimum_and_yielding(self):
        self.write(self.runs_dir, "cpu.max", "600000 100000\n")
        # fits_whole includes the check ceiling: 8 others leave 4 pieces (fits 2-CPU check).
        with self.others(8):
            self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (4, True))
            with self.others(1):
                self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (3, False))
                self.write(self.worker_dir, "cpu.max", "150000 100000\n")
                self.assertTrue(gate.fits_whole(SUITE, self.repo))
                with self.others(1):
                    self.assertFalse(gate.fits_whole(SUITE, self.repo))
        self.write(self.worker_dir, "cpu.max", None)
        # Unknown-cost holders count against shared budget, not this check's independent ceiling.
        with self.others(2, cost=None):
            with self.hold() as held:
                self.assertEqual((len(held.slots), held.more(held.slots, 0, COST)[0]), (4, []))
            with self.others(8, cost=None), self.hold() as held:
                self.assertEqual(len(held.slots), 2)
        # Tighter shared quota, outside CPU consumption, minimum progress, and yielding all hold.
        self.write(self.runs_dir, "cpu.max", "100000 100000\n")
        self.assertEqual(gate.places(*COST), 2)
        self.write(self.runs_dir, "cpu.max", "600000 100000\n")
        with patch.object(host, "_cpu_rates", return_value={self.runs_dir: 0.0, self.slice_dir: 0.0, self.cgroups: 7.0}):
            self.assertEqual(gate.places(*COST), 2)
        self.write(self.worker_dir, "cpu.max", "25000 100000\n")
        self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo), self.derived()), (0, False, 1))
        with self.hold() as held:
            self.assertEqual((len(held.slots), held.more(held.slots, 0, COST)[0]), (1, []))
        with self.others(1):    # the ceiling only slows a check in one piece
            ordinary = gate._acquire_gate_turn(None, None, None, "true", self.repo,
                                               context={"repo": str(self.repo)}, wait=False)
            self.assertEqual(len(ordinary.slots), 1)
            ordinary.release()
        self.write(self.worker_dir, "cpu.max", "150000 100000\n")
        self.write(self.worker_dir, "cpu.weight", f"{host.CPU_WEIGHT_MAX}\n")
        self.write(self.sibling_dir, "cpu.weight", "1\n")
        rates = host._Rates.fromkeys((self.runs_dir, self.slice_dir, self.cgroups, self.sibling_dir), 5.0)
        rates.steady = set(rates)
        with patch.object(host, "_cpu_rates", return_value=rates) as sample:
            self.assertEqual(gate.places(*COST), 3)
        self.assertEqual(sample.call_count, 1)

    def test_priority_cpu_and_memory_read_in_one_sample_window(self):
        mb = 1024 ** 2
        self.write(self.slice_dir, "memory.max", str(2000 * mb))
        self.write(self.slice_dir, "memory.stat", "inactive_file 0\n")
        self.write(self.worker_dir, "cpu.weight", f"{host.CPU_WEIGHT_MAX}\n")
        self.write(self.sibling_dir, "cpu.weight", "1\n")
        calls = []
        def cpu_rates(paths, *window):
            calls.append((list(paths), window))
            self.write(self.slice_dir, "memory.current", str(2000 * mb))
            return {path: 0.0 for path in paths}
        def turns(command):
            hold = gate._acquire_gate_turn(None, None, None, command, self.repo,
                                           context={"repo": str(self.repo)}, wait=False)
            if hold:
                count = len(hold.slots)
                hold.release()
                return count
            return 0
        self.membership.write_text(f"0::{self.worker_rel.replace('worker.scope', 'sibling.scope')}\n")
        with self.others(1, cost=(0.5, 500)), patch.object(host, "_cpu_rates", side_effect=cpu_rates), \
                patch.object(gate, "suite_cost", return_value=(None, 0.5, 500)):
            self.membership.write_text(f"0::{self.worker_rel}\n")
            for ask in (lambda: gate.places(0.5, 500), lambda: turns(SUITE), lambda: turns("true")):
                calls.clear()
                self.write(self.slice_dir, "memory.current", "0")
                self.assertEqual(ask(), 0)
                self.assertEqual(len(calls), 1)
                self.assertIn(self.sibling_dir, calls[0][0])
                self.assertEqual(int((self.slice_dir / "memory.current").read_text()), 2000 * mb)
        # Same-priority peer CPU activity in the single window blocks places and admission.
        self.write(self.slice_dir, "memory.max", None)
        self.write(self.runs_dir, "cpu.max", "400000 100000\n")
        self.write(self.sibling_dir, "cpu.weight", f"{host.CPU_WEIGHT_MAX}\n")
        paths = (self.sibling_dir, self.runs_dir, self.slice_dir, self.cgroups)
        with self.others(1, cost=(0.5, 500)), patch.object(gate, "suite_cost", return_value=(None, 0.5, 500)):
            for ask in (lambda: gate.places(0.5, 500), lambda: turns(SUITE), lambda: turns("true")):
                clock = [0.0]
                for path in paths:
                    self.write(path, "cpu.stat", "usage_usec 0\n")
                def advance(delay):
                    for path in paths:
                        prev = int((path / "cpu.stat").read_text().split()[1])
                        self.write(path, "cpu.stat", f"usage_usec {prev + round(3.8 * delay * 1_000_000)}\n")
                    clock[0] += delay
                with patch.object(host.time, "sleep", side_effect=advance), \
                        patch.object(host.time, "monotonic_ns",
                                     side_effect=lambda: round(clock[0] * 1_000_000_000)):
                    self.assertEqual(ask(), 0)
                self.assertAlmostEqual(clock[0], 0.1)

    def test_sibling_launch_forecast_supplied_injected_and_other_readers_unchanged(self):
        self.write(self.runs_dir, "cpu.max", "600000 100000\n")
        self.write(self.worker_dir, "cpu.max", "150000 100000\n")
        # Sibling worker with larger allowance is not penalized by this worker's 1.5-core cap.
        with self.hold() as held:
            self.assertEqual(len(held.slots), 3)
            self.membership.write_text(f"0::{self.worker_rel.replace('worker.scope', 'sibling.scope')}\n")
            with patch.object(os, "sched_getaffinity", return_value=set(range(8))):
                self.assertEqual(gate.places(*COST), 9)
                with self.hold(marked=False) as sib:
                    self.assertEqual(len(sib.slots), 9)
        self.membership.write_text(f"0::{self.worker_rel}\n")
        # Default readings, forecasts, supplied and injected readings never probe this check's mask.
        with patch.object(os, "sched_getaffinity", side_effect=AssertionError("must not probe")), \
                patch.object(host, "_check_cpu_limit", side_effect=AssertionError("must not probe")):
            self.assertNotIn("check_cpu_limit", host.host_readings())
            self.assertNotIn("check_cpu_limit", gate._run_readings())
            self.assertEqual((self.derived(unit=False), gate.whole_checks_that_fit(),
                              gate.claim_slot({"run_id": "new", "run_depth": 0}, launch=True)),
                             (12, int(6 / gate.HEAVY_CPUS), False))
            self.assertIn(f"heavy suites: {int(6 / gate.HEAVY_CPUS)} at once", gate.host_status_line())
            snap = {"cpus": 8, "load": 0, "free_mb": 32000}
            capped = {**snap, "check_cpu_limit": 1.5}
            self.assertEqual((self.derived(snap), self.derived(capped), self.derived(capped, unit=False),
                              host.host_readings(source=snap, check=True)), (16, 3, 16, snap))
            for payload, expected in ((snap, 16), (capped, 3)):
                with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(payload)}):
                    self.assertEqual(gate.places(*COST), expected)
        # Single-group and turn CPU readers stay unchanged (turn reader ignores cpuset.cpus.effective).
        self.write(self.worker_dir, "cpu.max", "max 100000\n")
        self.write(self.worker_dir, "cpuset.cpus.effective", "0\n")
        with patch.object(os, "sched_getaffinity", return_value=set(range(8))):
            self.assertEqual((host._slice_cpu_quota(self.runs_dir), host._caller_cpu_limit()), (6.0, 6.0))

    def test_injected_priority_needs_no_live_cgroup(self):
        os.environ.pop("AK_CGROUP_FILE", None)
        snap = {"cpus": 8, "free_mb": 32000, "check_cpu_limit": 1.5}
        os.environ["AK_HOST_READINGS"] = json.dumps(snap)
        with patch.object(orch, "run_slice_cgroup", side_effect=AssertionError("live runs")), \
                patch.object(orch, "slice_cgroup", side_effect=AssertionError("live slice")):
            self.assertEqual(gate.places(*COST), 3)
            os.environ.pop("AK_CGROUP_ROOT")
            self.assertEqual(gate.places(*COST), 3)
            self.assertEqual(host.host_readings(priority=True, slice_dir=orch.slice_cgroup), snap)

    def test_missing_invalid_symlink_and_real_affinity(self):
        self.set_host(load=None, mem=False)
        self.assertEqual(self.derived(), 4)
        self.set_host(load=0.0, mem=True)
        self.write(self.runs_dir, "cpu.max", "150000 100000\n")
        self.write(self.root, "secret.max", "50000 100000\n")
        (self.worker_dir / "cpu.max").symlink_to(self.root / "secret.max")
        r = self.background({self.worker_dir: 0.25}, lambda: None, cpu_dir=self.worker_dir)
        self.assertEqual((r["slice_cpu_quota"], r["check_cpu_limit"]), (0.5, 1.5))
        self.assertIn((0.5, 0.25), r["cpu_groups"])
        self.assertEqual(self.derived(), 3)
        shutil.rmtree(self.worker_dir)
        self.assertEqual(self.derived(), 3)
        self.write(self.runs_dir, "cpu.max", None)
        self.membership.write_text("0::/../escape\n")
        self.assertEqual(self.derived(), 4)
        with patch.object(os, "sched_getaffinity", side_effect=AttributeError):
            self.assertEqual(self.derived(), 16)
        for bad in (None, "2", True, False, 0, -1, float("nan"), float("inf"), float("-inf")):
            self.assertEqual(self.derived({"cpus": 8, "load": 0, "free_mb": 32000, "check_cpu_limit": bad}), 16)
        with patch.dict(os.environ, {"AK_HOST_READINGS": "{}"}):
            self.assertEqual((self.derived(), gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (1, 0, True))
        self.membership.unlink(missing_ok=True)
        if REAL_AFFINITY and hasattr(os, "sched_setaffinity") and len(orig := REAL_AFFINITY(0)) >= 2:
            with patch.object(os, "sched_getaffinity", REAL_AFFINITY):
                try:
                    os.sched_setaffinity(0, set(sorted(orig)[:2]))
                    self.assertEqual(self.derived(), 4)
                finally:
                    os.sched_setaffinity(0, orig)

    def test_spare_capacity_charges_each_price_and_confirms_what_it_sampled(self):
        pin, mb, read = config.HOME / config.CONFIG_NAME, 1024 ** 2, gate._run_readings
        pin.write_text("max_gates = 3\n")
        for group in (self.worker_dir, *self.worker_dir.parents):
            if group.is_relative_to(self.cgroups):
                self.write(group, "cpu.stat", "usage_usec 1000000\n")

        def fits(*others, change=lambda: None):
            allows = gate.spare_capacity(COST)
            change()
            return allows(list(others))

        def around(refresh, first, then):
            """`first` and `then` on each side of the CPU sample, or of the memory refresh."""
            def reading(**modes):
                if bool(modes.get("memory_only")) != refresh:
                    return read(**modes)
                first()
                try:
                    return read(**modes)
                finally:
                    then()
            return patch.object(gate, "_run_readings", reading)

        def writes(directory, name, text):
            return lambda: self.write(directory, name, text)

        # The 2-CPU affinity holds it beside two at 0.5; not beside 1.6, an unknown price or the
        # pinned 3, nor once the pin falls to 0 after the sample, nor with a setting unknown.
        self.assertTrue(fits((*COST, None), (*COST, None)))
        for others in ([(1.6, 1, None)], [None], [(0.1, 1, None)] * 3):
            self.assertFalse(fits(*others))
        self.assertFalse(fits(change=writes(config.HOME, config.CONFIG_NAME, "max_gates = 0\n")))
        pin.write_text(f"min_free_mb = 1{'0' * 309}\n")
        self.assertFalse(fits())
        pin.unlink()
        pin.symlink_to(self.root / "gone.toml")
        self.assertFalse(fits())
        pin.unlink()
        pin.write_text("max_gates = 3\n")
        # Nor a poll after its sample began, spent waiting for the places lock or sampling.
        with patch.object(gate.time, "monotonic", return_value=0) as clock:
            allows = gate.spare_capacity(COST)
            self.assertTrue(allows([]))
            clock.return_value = gate.GATE_POLL + 1
            self.assertFalse(allows([]))
            clock.return_value = 0
            with around(False, lambda: None,
                        lambda: setattr(clock, "return_value", gate.GATE_POLL + 1)):
                self.assertFalse(fits())
        # Memory under a ceiling is charged too, and a cap lifted only while memory is read
        # still holds; `max` and a missing controller set none.
        self.write(self.runs_dir, "memory.current", "0\n")
        self.write(self.runs_dir, "memory.max", f"{1000 * mb}\n")
        self.assertEqual((fits((*COST, None)), fits((*COST, None), (*COST, None))), (True, False))
        self.write(self.runs_dir, "memory.max", f"{300 * mb}\n")
        with around(True, writes(self.runs_dir, "memory.max", "max\n"),
                    writes(self.runs_dir, "memory.max", f"{300 * mb}\n")):
            self.assertFalse(fits())
        self.write(self.runs_dir, "memory.max", "max\n")
        self.assertTrue(fits())
        self.write(self.runs_dir, "memory.max", None)
        # A ceiling or pressure there but unread or unlike one, or a cgroup unread, leaves no room
        # known.
        for directory, name in ((self.runs_dir, "memory.max"), (self.slice_dir, "memory.pressure")):
            (directory / name).symlink_to(self.root / "nowhere")
            self.assertFalse(fits())
            (directory / name).unlink()
        for name, text in (("cpu.max", "lots\n"), ("cpu.max", "max junk\n"),
                           ("cpuset.cpus.effective", "max\n")):
            self.write(self.runs_dir, name, text)
            self.assertFalse(fits())
            self.write(self.runs_dir, name, None)
        for membership in ("", "0::/gone.scope\n"):
            self.membership.write_text(membership)
            self.assertFalse(fits())
        self.membership.write_text(f"0::{self.worker_rel}\n")
        # A cap set after the sample, or lifted only while it ran, or a capped parent's own use,
        # even with its cap moved to an idle child only while the sample ran, leaves no room.
        with around(False, lambda: None, writes(self.slice_dir, "cpu.max", "100000 100000\n")):
            self.assertFalse(fits())
        self.assertTrue(fits())
        self.write(self.slice_dir, "cpu.max", "20000 100000\n")
        with around(False, writes(self.slice_dir, "cpu.max", "100000 100000\n"),
                    writes(self.slice_dir, "cpu.max", "20000 100000\n")):
            self.assertFalse(fits())
        def one_core(on_slice=True):    # on the busy slice, or on its idle runs slice instead
            cap = "100000 100000\n"
            return lambda: (self.write(self.slice_dir, "cpu.max", cap if on_slice else None),
                            self.write(self.runs_dir, "cpu.max", None if on_slice else cap))

        one_core()()
        for during in (one_core(), one_core(False)):
            self.write(self.slice_dir, "cpu.stat", "usage_usec 1000000\n")
            with patch.object(host.time, "sleep", side_effect=lambda _: self.write(
                    self.slice_dir, "cpu.stat", "usage_usec 1600000\n")) as advance, \
                    patch.object(host.time, "monotonic_ns", side_effect=lambda: int(advance.called) * 1000000000), \
                    around(False, during, one_core()):
                self.assertFalse(fits())
        with patch.object(host, "_cpu_rates", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            gate.spare_capacity(COST)
        # An injected snapshot fits only whole, every CPU group with its use and pressure read.
        snap = {"cpus": 8, "slice_cpu_used": 0, "slice_cpu_quota": 8, "check_cpu_limit": 2,
                "free_mb": 16000, "mem_total_mb": 32000}
        for bad in ({}, {"cpu_groups": []}, {"cpu_groups": [[1, -1]]}, {"cpu_groups": [[1]]},
                    {"memory_groups": [["/a.scope", 0]]}, *({"slice_memory_pressure": value}
                                                            for value in ("?", None, -1))):
            with patch.dict(os.environ, AK_HOST_READINGS=json.dumps({**snap, **bad})):
                self.assertEqual(fits(), not bad, bad)


class InheritedCpuPlacement(CpuPlacement):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(orch, "user_manager", return_value=False))
        self.affinity = self.enterContext(patch.object(os, "sched_getaffinity", return_value=set(range(8))))
        outside = self.slice_dir.parent / "acme.slice/acme-runs.slice"
        self.work, self.other = outside / "work.scope", outside / "other.scope"
        self.seat = self.slice_dir / "agentkit-seats.slice/seat.scope"
        self.join(self.work)

    def join(self, group):
        group.mkdir(parents=True, exist_ok=True)
        self.membership.write_text(f"0::{Path('/') / group.relative_to(self.cgroups)}\n")

    def ticking(self, busy):
        """Each call moves every processor on by 100 ticks, `busy` for its share of them."""
        now, spent = 0, Counter()

        def stat():
            nonlocal now
            now += 100
            spent.update({cpu: round(100 * share) for cpu, share in busy.items()})
            self.write(self.proc, "stat", "".join(
                f"cpu{c} {spent[c]} 0 0 {now - spent[c]} 0 0 0 0\n" for c in range(8)))

        stat()
        return stat

    def confine(self, group, cpus, quota=None):
        """Run in `group`, kept to `cpus` and to `quota` cores."""
        self.join(group)
        self.write(group, "cpuset.cpus.effective", f"{cpus}\n")
        self.write(group, "cpu.max", quota and f"{round(quota * 100000)} 100000\n")
        host._parse_cpuset_effective(cpus, ranges := [])
        self.affinity.return_value = {cpu for span in ranges for cpu in span}

    def test_busy_caller_with_and_without_run_marker(self):
        self.set_host(1.5)
        for mode in ("quota", "cpuset", "affinity"):
            self.write(self.work, "cpu.max", "200000 100000\n" if mode == "quota" else None)
            self.write(self.work, "cpuset.cpus.effective", "0-1\n" if mode == "cpuset" else None)
            self.affinity.return_value = {0, 1} if mode == "affinity" else set(range(8))
            for marked in (False, True):
                with self.subTest(mode=mode, marked=marked), self.clock({self.cgroups: 1.5, self.work: 1.5}), \
                        self.hold(marked=marked) as held:
                    self.assertEqual((self.derived(unit=False), self.derived(), len(held.slots)), (1, 1, 1))
                    self.assertFalse(gate.fits_whole(SUITE, self.repo))
                    self.assertEqual(held.more(held.slots, 1, COST)[0], [])
                    self.assertIn("heavy suites: 1 at once", gate.host_status_line())

    def test_sampling_does_not_hide_a_free_turn(self):
        self.write(self.work, "cpu.max", "50000 100000\n")
        rates = {self.cgroups: 0, self.work: 0}
        with self.clock(rates), self.hold() as held:
            self.assertEqual(len(held.slots), 1)

        flock, events = fcntl.flock, []

        def probe(slot, flags):
            flock(slot, flags)
            if flags == fcntl.LOCK_SH | fcntl.LOCK_NB:
                events.append(Path(slot.name))
                # A grant must not reach its exclusive turn probe while ours looks like a holder.
                with (config.RUNS / ".heavy-costs").open("a") as costs, self.assertRaises(BlockingIOError):
                    flock(costs, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def during_sample():
            with gate._place_costs(wait=False):
                events.append("sampling")

        with self.clock(rates, during_sample), patch.object(fcntl, "flock", probe):
            gate._run_readings()
        self.assertEqual(events, [gate.gate_lock(None, 0), "sampling"])
        with self.clock(rates), self.hold() as held:
            self.assertEqual(len(held.slots), 1)

    def test_sampling_needs_neither_a_pool_nor_the_costs_lock(self):
        rates = {self.cgroups: 0.25, self.work: 0.25}
        with patch.object(config, "RUNS", self.root / "empty"), self.clock(rates):
            self.assertEqual(gate._run_readings()["slice_cpu_used"], 0.25)
            self.assertFalse(config.RUNS.exists())
            config.RUNS.mkdir()
            self.assertEqual(gate._run_readings()["slice_cpu_used"], 0.25)
            self.assertEqual(list(config.RUNS.iterdir()), [])
            gate.gate_lock(None, 0).touch()
            (config.RUNS / ".heavy-costs").mkdir()    # cannot open the lock file
            self.assertEqual(gate._run_readings()["slice_cpu_used"], 0.25)

        flock = fcntl.flock

        def never_wait(slot, flags):
            self.assertEqual(Path(slot.name), config.RUNS / ".heavy-costs")
            self.assertTrue(flags & fcntl.LOCK_NB)
            return flock(slot, flags)

        self.join(self.other)
        self.write(self.other, "cpu.max", "50000 100000\n")
        with self.clock({**rates, self.other: 0.25}), self.hold():
            self.join(self.work)
            self.assertEqual(gate._run_readings()["holder_usage"][str(self.other)], 0.25)
            with gate._place_costs(), patch.object(fcntl, "flock", never_wait):
                readings = gate._run_readings()
                self.assertEqual(readings["slice_cpu_used"], 0.25)
                self.assertNotIn(str(self.other), readings["holder_usage"])

    def test_pending_turns_under_each_shared_quota(self):
        self.join(self.other)
        for group in (self.work, self.other):
            self.write(group, "cpu.max", "200000 100000\n")
        alias = self.root / "cg-alias"
        alias.symlink_to(self.cgroups)
        with self.clock({self.cgroups: 0, self.work: 0, self.other: 0}), self.hold() as other:
            self.join(self.work)
            self.assertEqual((len(other.slots), gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (4, 4, True))
            with self.hold() as mine:
                self.assertEqual(len(mine.slots), 4)
                for root in (self.cgroups, alias, os.path.relpath(self.cgroups)):
                    with patch.dict(os.environ, AK_CGROUP_ROOT=str(root)):
                        self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (0, False))
                        self.assertIsNone(gate._acquire_gate_turn(self.run_dir, None, None, SUITE, self.repo, wait=False))
        self.write(self.work.parent, "cpu.max", "200000 100000\n")
        for used, spare in ((0, 0), (0.5, 1)):
            self.join(self.work)
            rates = {self.cgroups: 1.5, self.work.parent: 1.5, self.work: used, self.other: 1.5 - used}
            with self.clock(rates), self.hold() as held:
                self.assertEqual((len(held.slots), gate.places(*COST)), (1, spare))
                self.join(self.work.parent / "peer.scope")
                self.assertEqual(gate.places(*COST), spare)

    def test_one_interval_across_move_or_shrink(self):
        self.other.mkdir()
        for group in (self.work, self.other, self.worker_dir):
            self.write(group, "cpu.max", "200000 100000\n")
        rates = {self.cgroups: 0, self.runs_dir: 0, self.work: 0, self.other: 0}

        move = lambda: self.join(self.other)
        shrink = lambda: self.write(self.work, "cpu.max", "50000 100000\n")

        def replace():
            self.work.rename(self.root / "retired")
            self.work.mkdir()

        for start in (self.work, self.worker_dir):
            self.join(start)
            with self.clock(rates, move) as sleep, self.hold() as held:
                sleep.assert_called_once_with(0.1)
                self.assertEqual(len(held.slots), 1)
                held.slots += held.more(held.slots, 0, COST)[0]
                self.assertEqual(len(held.slots), 4)
        for start, change, spare in ((self.work, move, 0), (self.worker_dir, move, 0),
                                     (self.work, shrink, 1), (self.work, replace, 0)):
            self.join(start)
            with self.clock(rates, change) as sleep:
                self.assertEqual(gate.places(*COST), spare)
                sleep.assert_called_once_with(0.1)

    def test_affinity_counts_busy_cpus_and_pending_pieces(self):
        self.affinity.return_value = {0, 1}
        for group, busy, want in ((self.cgroups, range(2, 8), 4), (self.work, range(2, 8), 4), (self.work, {0}, 2)):
            self.join(group)
            with self.clock({group: 0, self.cgroups: len(busy)}, self.ticking(dict.fromkeys(busy, 1))):
                self.assertEqual((self.derived(unit=False), gate.places(*COST)), (want, want))
                self.assertEqual(gate.fits_whole(SUITE, self.repo), want == 4)
                with self.hold() as held:
                    self.assertEqual((len(held.slots), held.more(held.slots, 0, COST)[0]), (want, []))
                    self.assertEqual(gate.places(*COST), 0)
                    if want == 2:
                        self.join(self.other)
                        for cpus, spare in (("2-3", want), ("0-1", 0)):
                            self.write(group.parent, "cpuset.cpus.effective", cpus)
                            self.assertEqual(gate.places(*COST), spare)

    def fits(self, held, more):
        """Beside `held` turns every reading here gives `more`, and a suite takes just those."""
        self.assertEqual((gate.places(*COST), self.derived(running=None)), (more, max(1, held + more)))
        if not more:
            self.assertIsNone(gate._acquire_gate_turn(self.run_dir, None, None, SUITE, self.repo, wait=False))
            return
        with self.hold() as mine:
            self.assertEqual((len(mine.slots), mine.more(mine.slots, 0, COST)[0]), (more, []))
            self.assertEqual(gate.places(*COST), 0)
        self.assertEqual(gate.places(*COST), more)

    def test_pending_pieces_share_processors_across_scopes(self):
        rates = {self.cgroups: 1, self.work: 0, self.other: 0}
        for theirs, ours, quota, held, more in (
                ("0-1", "0-1", None, 2, 0), ("2-3", "0-1", None, 4, 2), ("1", "0-2", None, 2, 2),
                ("1-2", "0-1", None, 4, 0), ("0-2", "0-1", None, 4, 0),
                ("0-2", "0-1", 0.5, 1, 2), ("0-1", "0-1", 0.5, 1, 1)):
            with self.subTest(theirs=theirs, ours=ours, quota=quota):
                self.confine(self.work, ours)
                self.confine(self.other, theirs, quota)
                with self.clock(rates, self.ticking({0: 1})):
                    with self.hold() as other:
                        self.assertEqual(len(other.slots), held)
                        self.confine(self.work, ours)
                        self.fits(held, more)
                    self.fits(0, 2 * len(self.affinity.return_value - {0}))
        # What a holder comes to use stands in for what it reserved; use no processor shows frees nothing.
        for theirs, ours, quota, used, shown, held, more in (
                ("0-1", "0-1", 0.5, 0.5, 0.5, 1, 1), ("1-2", "1", None, 2, 0, 4, 0)):
            self.confine(self.other, theirs, quota)
            with self.subTest(used=used), self.clock(rates, self.ticking({0: 1})), self.hold():
                self.confine(self.work, ours)
                with self.clock({**rates, self.cgroups: 1 + used, self.other: used},
                                self.ticking({0: 1, 1: shown})):
                    self.fits(held, more)

    def test_three_scopes_fill_a_processor_no_two_of_them_do(self):
        scopes = [self.other.with_name(f"peer{n}.scope") for n in range(3)]
        rates = {self.cgroups: 1, self.work: 0, **dict.fromkeys(scopes, 0)}
        for held in ((("1-2", 1.5), ("1,3", 1.5), ("1,4", 0.5)), (("1-2", 1.5), ("1,4", 0.5), ("1,3", 1.5)),
                     (("1-2", 1.5), ("2-3", 1.5), ("1,4", 0.5))):
            self.join(self.work)
            for scope in scopes:
                self.join(scope)
            with self.subTest(held=held), self.clock(rates, self.ticking({0: 1})), ExitStack() as turns:
                for scope, (cpus, quota) in zip(scopes, held):
                    self.confine(scope, cpus, quota)
                    self.assertEqual(len(turns.enter_context(self.hold()).slots), 2 * quota)
                for cpus, more in (("1", 0), ("1,5", 2)):
                    self.confine(self.work, cpus)
                    self.fits(7, more)

    def test_a_slice_keeps_the_scope_inside_it_to_its_processors(self):
        first, second = self.cgroups / "a.slice/a.scope", self.cgroups / "b.slice/b.scope"
        for theirs, held, more in (("0-1", 2, 0), ("2-3", 4, 2)):
            for scope, cpus in ((second, "0-1"), (first, theirs)):    # only the slice lists them
                self.confine(scope.parent, cpus)
                self.join(scope)
            rates = {self.cgroups: 1, **dict.fromkeys((first, second, first.parent, second.parent), 0)}
            with self.subTest(theirs=theirs), self.clock(rates, self.ticking({0: 1})), self.hold() as other:
                self.assertEqual(len(other.slots), held)
                self.affinity.return_value = {0, 1}
                self.join(second)
                self.fits(held, more)

    def test_a_scope_that_takes_turns_during_a_sample_is_counted_at_the_next_look(self):
        rates = {self.cgroups: 1, self.work: 0, self.other: 0}
        for theirs, held, more in (("0-1", 2, 0), ("2-3", 4, 2)):
            tick, taken = self.ticking({0: 1}), []

            def start():
                tick()
                if not taken:
                    taken.append(None)    # its own sample comes back here
                    self.confine(self.other, theirs)
                    taken[0] = turns.enter_context(self.hold())
                    self.confine(self.work, "0-1")

            self.confine(self.other, theirs)
            self.confine(self.work, "0-1")
            with self.subTest(theirs=theirs), ExitStack() as turns, self.clock(rates, start):
                self.assertIsNone(gate._acquire_gate_turn(self.run_dir, None, None, SUITE, self.repo, wait=False))
                self.assertEqual(len(taken[0].slots), held)
                self.fits(held, more)

    def test_a_scope_whose_processors_cannot_be_read_is_not_charged_for_them(self):
        def replace():
            self.other.rename(self.root / "retired")
            self.confine(self.other, "0-1")
            self.join(self.work)

        tick = self.ticking({0: 1})
        for case, mask, change, more in (
                ("read", "0-1", tick, 0), ("missing", None, tick, 2), ("malformed", "1-0", tick, 2),
                ("longer than the host", "0-99999999999", tick, 2), ("no use read", "0-1", tick, 2),
                ("no ticks for its processor", "1,9", tick, 2),
                ("no ticks", "0-1", lambda: self.write(self.proc, "stat", None), 4),
                ("made again", "0-1", lambda: (tick(), replace()), 2)):
            self.confine(self.other, "0-1")
            tick()
            rates = {self.cgroups: 1, self.work: 0, self.other: 0}
            with self.subTest(case), self.clock(rates, tick), self.hold():
                self.confine(self.work, "0-1")
                self.write(self.other, "cpuset.cpus.effective", mask)
                if case == "no use read":
                    self.write(self.other, "cpu.stat", None)
                    del rates[self.other]
                with self.clock(rates, change):
                    self.assertEqual(gate.places(*COST), more)

    def test_managed_seat_forecast_and_local_check(self):
        self.join(self.seat)
        self.write(self.runs_dir, "cpu.max", "200000 100000\n")
        self.write(self.seat, "cpu.max", "300000 100000\n")
        orch.user_manager.return_value = True
        with self.clock({self.cgroups: 0, self.slice_dir: 0, self.runs_dir: 0, self.seat: 0}):
            with patch.object(os, "sched_getaffinity", side_effect=AssertionError("mask")):
                self.assertEqual((self.derived(unit=False), gate.whole_checks_that_fit()), (4, 2))
                self.assertIn("heavy suites: 2 at once", gate.host_status_line())
            with self.hold() as held:
                self.assertEqual(len(held.slots), 6)
        self.write(self.slice_dir, "cpu.max", "200000 100000\n")
        with self.clock({self.cgroups: 2, self.slice_dir: 2, self.runs_dir: 2, self.seat: 0}):
            self.assertEqual((gate.places(*COST), gate.fits_whole(SUITE, self.repo)), (0, False))

    def test_status_follows_launch(self):
        self.join(self.seat)
        home = self.enterContext(Home())
        home.env.update(AK_MIN_FREE_MB="0", AK_CGROUP_ROOT=str(self.cgroups),
                        AK_CGROUP_FILE=str(self.membership), AGENTKIT_TMUX_SOCKET=orch.SOCKET)
        self.write(self.cgroups, "cpu.stat", "usage_usec 0\n")
        self.write(self.runs_dir, "cpu.max", "70000 100000\n")
        self.write(self.seat, "cpu.max", "140000 100000\n")
        for want in (2, 1):
            if want == 1:
                self.addCleanup(Manager(home).close)
            result = home.ak("run", "status")
            self.assertEqual(result.code, 0, result.err)
            self.assertIn(f"heavy suites: {want} at once", result.out)

    def test_unrelated_runs_and_memory(self):
        self.other.mkdir()
        self.write(self.work, "cpu.weight", f"{host.CPU_WEIGHT_MAX}\n")
        self.write(self.other, "cpu.weight", "1\n")
        self.write(self.work, "cpu.max", "200000 100000\n")
        self.write(self.slice_dir, "memory.high", str(2000 * 1024 ** 2))
        self.write(self.slice_dir, "memory.current", str(500 * 1024 ** 2))
        self.write(self.slice_dir, "memory.stat", "inactive_file 0\n")
        with self.clock({self.cgroups: 3, self.runs_dir: 2, self.work: 1.5, self.other: 1.5}):
            readings = gate._run_readings()
            self.assertEqual((gate.places(*COST), readings["slice_memory_high_mb"],
                              readings["slice_memory_used_mb"]), (1, 2000, 500))
            with patch.dict(os.environ, AK_HOST_READINGS='{"cpus":8,"slice_cpu_used":2}'):
                self.assertEqual(gate._room_readings()["slice_cpu_used"], 2)

    def test_missing_counters_and_supplied_readings(self):
        self.set_host(7.5)
        self.affinity.return_value = {0, 1}
        self.assertEqual((self.derived(unit=False), gate.places(*COST)), (1, 1))
        with self.hold() as held:
            self.assertEqual(len(held.slots), 1)
        snap = {"cpus": 8, "load": 0, "free_mb": 32000}
        with patch.dict(os.environ, AK_HOST_READINGS=json.dumps(snap)), \
                patch.object(host.time, "sleep", side_effect=AssertionError("sleep")):
            orch.user_manager.side_effect = self.affinity.side_effect = AssertionError("live")
            self.assertEqual((gate._run_readings(), host.host_readings(source=snap, inherit_cpu=True),
                              gate.places(*COST)), (snap, snap, 16))


if __name__ == "__main__":
    unittest.main()
