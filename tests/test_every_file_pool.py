"""The file sweep grows with memory and runs one file at a time during live CPU contention, as
a piece of a sharded run, or as a run of the tests ak names.

Offline: injected readings, controlled futures and cgroup files in a temporary HOME.
"""

from concurrent.futures import Future
from contextlib import redirect_stdout
import io
import os
import re
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
import every_file
from agentkit import gate, host

CALM = {"cpus": 8, "load": 50, "cpu_pressure": 12, "free_mb": 4600}
# Each run of the file notes itself in the checkout; it passes from its second run on.
FLAKY = '''import pathlib, sys
log = pathlib.Path("runs")
log.write_text(log.read_text() + "run\\n" if log.exists() else "run\\n")
run = len(log.read_text().splitlines())
if run < 2:
    sys.exit(f"acme run {run}")
print("TESTS_RUN=1")
'''


class EveryFilePool(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-every-file-pool-", dir=REPO)))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root)}))
        for key in gate.SUITE_CONTROLS:
            os.environ.pop(key, None)

    def test_waiters_can_outnumber_cores_and_scale_with_memory(self):
        small = every_file.pool_limit(CALM)
        large = every_file.pool_limit({**CALM, "free_mb": 9200})
        self.assertGreater(small, CALM["cpus"])
        self.assertEqual(large, 2 * small)
        # A CPU quota is not a cost per waiting file either.
        self.assertEqual(every_file.pool_limit({**CALM, "slice_cpu_quota": 2,
                                               "slice_cpu_used": 0.1}), small)

    def test_background_stalls_allow_growth_up_to_the_pressure_ceiling(self):
        # Nonzero readings are normal on an idle-ish host; none can require a zero sample.
        for pressure in (0.01, 2, 3, 12, 20):
            with self.subTest(pressure=pressure):
                self.assertGreater(every_file.pool_limit(
                    {**CALM, "cpu_pressure": pressure}), CALM["cpus"])

    def test_high_pressure_keeps_the_pool_serial(self):
        for free in (0, 4600):
            for pressure in (20.01, 50, 100):
                with self.subTest(free=free, pressure=pressure):
                    self.assertEqual(every_file.pool_limit(
                        {**CALM, "free_mb": free, "cpu_pressure": pressure}), 1)
        self.assertEqual(every_file.pool_limit({**CALM, "slice_cpu_quota": 2,
                                               "slice_cpu_used": 2}), 1)

    def test_every_memory_bound_applies_including_an_enclosing_cgroup(self):
        for extra in ({"free_mb": 460},
                      {"slice_memory_high_mb": 1000, "slice_memory_used_mb": 540},
                      {"unit_memory_high_mb": 1000, "unit_memory_current_mb": 540},
                      {"unit_limits": [[0, 10000], [540, 1000]]}):
            with self.subTest(extra=extra):
                self.assertEqual(every_file.pool_limit({**CALM, **extra}), 2)

    def test_unreadable_or_small_hosts_stay_serial(self):
        for readings in ({}, {"free_mb": 4600}, {"cpu_pressure": 12},
                         {**CALM, "free_mb": 10}):
            with self.subTest(readings=readings):
                self.assertEqual(every_file.pool_limit(readings), 1)

    def sweep(self, snapshots, count=6, finish_each=False):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "smoke.sh").write_text("#!/bin/bash\n")
        for n in range(count):
            (tests / f"test_acme_{n}.py").write_text('print("TESTS_RUN=1")\n')
        starts, futures, polls = [], [], []

        def reading(**_kw):
            self.assertLess(len(polls), 30, "the sweep stopped admitting files")
            snapshot = snapshots[min(len(polls), len(snapshots) - 1)]
            polls.append(snapshot)
            return snapshot

        def submit(_run, root, path, env, **_kw):
            starts.append((path.name, len(polls)))
            future = Future()
            futures.append(future)
            return future

        def finish(_running, **_kw):
            if finish_each or len(starts) == count:
                for future in futures:
                    if not future.done():
                        future.set_result((0, "TESTS_RUN=1\n", 49))

        out = io.StringIO()
        with patch.object(host, "host_readings", side_effect=reading), \
                patch.object(every_file, "ThreadPoolExecutor") as pool, \
                patch.object(every_file, "wait", side_effect=finish), \
                patch.object(every_file.time, "sleep"), redirect_stdout(out):
            pool.return_value.__enter__.return_value.submit.side_effect = submit
            self.assertEqual(every_file.main(self.root), 0)
        self.assertCountEqual([name for name, _ in starts],
                              [f"test_acme_{n}.py" for n in range(count)])
        self.assertEqual(out.getvalue().count("PASS  tests/test_"), count)
        return [poll for _, poll in starts], out.getvalue()

    def test_pressure_and_memory_are_reread_before_each_start(self):
        starts, out = self.sweep([
            {**CALM, "cpu_pressure": 40},  # the first file starts: one always runs
            CALM,                        # the second file starts
            {**CALM, "cpu_pressure": 21},  # no queued file joins under high pressure
            {**CALM, "cpu_pressure": 50},
            CALM,                        # the third file starts
            {**CALM, "free_mb": 230},     # existing files keep their reservations
            {**CALM, "free_mb": 230},
            CALM])                       # memory recovered; the pool grows again
        self.assertEqual(starts, [1, 2, 5, 8, 9, 10])
        self.assertIn(", 6 at once,", out)

    def test_sustained_high_pressure_still_runs_every_file_one_at_a_time(self):
        # Other work can keep the host contended longer than the gate waits for any output.
        starts, out = self.sweep([{**CALM, "cpu_pressure": 90}], count=3, finish_each=True)
        self.assertEqual(starts, [1, 2, 3])
        self.assertIn(", 1 at once,", out)

    def test_persistent_background_stalls_let_a_sweep_start_and_grow(self):
        starts, out = self.sweep([CALM], count=9)
        self.assertEqual(starts, list(range(1, 10)))
        self.assertIn(", 9 at once,", out)

    def test_losing_cpu_readings_stops_growth_without_stranding_files(self):
        starts, out = self.sweep([CALM, {"free_mb": 4600}], finish_each=True)
        self.assertEqual(starts, list(range(1, 7)))
        self.assertIn(", 1 at once,", out)

    def at_once(self, piece, only=()):
        """The `N at once` line of the piece `piece` (AK_SHARD) of nine files on a calm host with
        memory for many, a file ending only once the sweep waits without having started one;
        with `only`, those the file AK_ONLY names list."""
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "smoke.sh").write_text("#!/bin/bash\n")
        for n in range(9):
            (tests / f"test_acme_{n}.py").write_text('print("TESTS_RUN=1")\n')
        listed = self.root / "only"
        listed.write_text("".join(f"{test}\n" for test in only))
        files, fresh = [], []

        def submit(*_args, **_kw):
            files.append(Future())
            fresh.append(files[-1])
            return files[-1]

        def finish(_running, **_kw):
            for file in files if not fresh else ():
                if not file.done():
                    file.set_result((0, "TESTS_RUN=1\n", 49))
            fresh.clear()

        out = io.StringIO()
        with patch.dict(os.environ, {"AK_SHARD": piece, "AK_ONLY": str(listed) if only else ""}), \
                patch.object(host, "host_readings", return_value=CALM), \
                patch.object(every_file, "ThreadPoolExecutor") as pool, \
                patch.object(every_file, "wait", side_effect=finish), redirect_stdout(out):
            pool.return_value.__enter__.return_value.submit.side_effect = submit
            self.assertEqual(every_file.main(self.root), 0)
        return re.search(r", (\d+) at once,", out.getvalue())[1]

    def test_a_piece_of_a_sharded_run_runs_its_files_one_at_a_time(self):
        self.assertEqual(self.at_once("2/3"), "1")

    def test_a_whole_run_still_runs_as_many_at_once_as_memory_fits(self):
        self.assertEqual(self.at_once("1/1"), "9")

    def test_a_run_of_the_tests_ak_names_runs_them_one_at_a_time(self):
        # ak runs them beside others on no turn of their own: on 24 Nov 2026 six rounds' tests ran
        # side by side, each of them 23 to 29 files at once, at ten times their seconds, and failed
        self.assertEqual(self.at_once("1/1", [f"tests/test_acme_{n}.py" for n in range(9)]), "1")

    def test_an_empty_sweep_needs_no_host_readings(self):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "smoke.sh").write_text("#!/bin/bash\n")
        with patch.object(host, "host_readings", side_effect=AssertionError("host read")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(every_file.main(self.root), 0)

    def piece(self, **files):
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "smoke.sh").write_text("#!/bin/bash\n")
        for name, body in files.items():
            (tests / f"{name}.py").write_text(body)
        out = io.StringIO()
        with patch.object(host, "host_readings", return_value=CALM), redirect_stdout(out):
            code = every_file.main(self.root)
        return code, out.getvalue()

    def test_a_file_that_fails_then_passes_on_its_re_run_is_flaky_and_passes(self):
        code, out = self.piece(test_acme=FLAKY, test_widget='print("TESTS_RUN=1")\n')
        self.assertEqual(code, 0, out)
        self.assertIn("flaky: tests/test_acme.py failed, then passed on its re-run\n"
                      "      acme run 1\n", out)
        self.assertIn("test files: 2 passed (1 flaky), 0 failed,", out)

    def test_a_file_that_fails_twice_fails_the_piece_with_its_re_runs_last_lines(self):
        code, out = self.piece(test_acme=FLAKY.replace("run < 2", "run < 3"),
                               test_widget='print("TESTS_RUN=1")\n')
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL  tests/test_acme.py: exit 1 after", out)
        self.assertIn("      acme run 2\n", out)
        self.assertNotIn("acme run 1", out)
        self.assertIn("test files: 1 passed, 1 failed,", out)

    def test_a_screenful_of_output_does_not_hide_the_failing_case(self):
        body = '''import unittest
from pathlib import Path
class Widget(unittest.TestCase):
    def test_removing_row(self):
        screen = "screen\\n" + "row\\n" * 30 + "last row"
        if Path(__file__).stem == "test_error":
            raise ValueError(screen)
        seen = Path("seen")
        if not seen.exists():
            seen.touch()
            self.fail(screen)
unittest.main()
'''
        code, out = self.piece(test_widget=body, test_error=body)
        self.assertEqual(code, 1, out)
        self.assertIn("1 flaky", out)
        for heading in ("FAIL", "ERROR"):
            self.assertEqual(out.count(f"      {heading}: test_removing_row"), 1, out)
        self.assertEqual(out.count("      last row"), 2, out)

    def test_last_lines_keep_only_a_missing_heading_from_the_last_case(self):
        sep = unittest.TextTestResult.separator1
        first, last = "FAIL: test_one", "ERROR: test_two"
        tail = [str(n) for n in range(every_file.TAIL)]
        for lines, expected in (([sep, first, sep, last, *tail], [last, *tail]),
                                ([sep, first, sep, last, *tail[1:]], [last, *tail[1:]]),
                                ([sep, last, first, *tail], [last, *tail]),
                                ([sep, last, *tail, last], [last, *tail[1:], last]),
                                ([first, *tail], tail)):
            self.assertEqual(list(every_file.failure_lines("\n".join(lines))), expected)

    def test_the_re_run_starts_only_after_every_other_file_has_finished(self):
        slow = ('import pathlib, time\ntime.sleep(0.5)\n'
                'pathlib.Path("finished").touch()\nprint("TESTS_RUN=1")\n')
        beside = 'sys.exit(0 if pathlib.Path("finished").exists() else "ran beside another")\n'
        code, out = self.piece(test_acme=FLAKY + beside, test_widget=slow)
        self.assertEqual(code, 0, out)
        self.assertIn("flaky: tests/test_acme.py failed, then passed on its re-run\n", out)

    def test_a_failed_file_is_named_as_it_ends_not_once_the_pool_has_drained(self):
        # Its re-run waits for every other file: silent until then, a long piece looks hung.
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "smoke.sh").write_text("#!/bin/bash\n")
        for name in ("test_acme", "test_widget"):
            (tests / f"{name}.py").write_text('print("TESTS_RUN=1")\n')
        out, seen = io.StringIO(), []

        def run(*_args, **_kw):
            seen.append(out.getvalue().count("RETRY tests/"))
            return 1, "", 1

        with patch.object(host, "host_readings", return_value={**CALM, "free_mb": 230}), \
                patch.object(every_file, "run_file", side_effect=run), redirect_stdout(out):
            self.assertEqual(every_file.main(self.root), 1)
        self.assertEqual(seen, [0, 1, 2, 2], out.getvalue())

    def pressure_file(self, path, total):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"some avg10=90.00 avg60=80.00 avg300=70.00 total={total}\n"
                        "full avg10=0.00 avg60=0.00 avg300=0.00 total=999999999\n")

    def test_pressure_measures_current_stalls_over_actual_elapsed_time(self):
        system, scope = self.root / "cpu", self.root / "cpu.pressure"
        self.pressure_file(system, 100000)
        self.pressure_file(scope, 200000)

        def advance(_delay):
            self.pressure_file(system, 110000)
            self.pressure_file(scope, 240000)

        with patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 10_200_000_000 if sleep.called else 10_000_000_000):
            # Wakeup took twice the requested window; the busiest group's current rate wins.
            self.assertAlmostEqual(host._cpu_pressure({system, scope}, 0.1), 20)

    def test_old_average_does_not_hide_recovery_and_bad_counters_are_unknown(self):
        path = self.root / "cpu"
        self.pressure_file(path, 100000)
        with patch.object(host.time, "sleep"), \
                patch.object(host.time, "monotonic_ns",
                             side_effect=[10_000_000_000, 10_100_000_000]):
            self.assertEqual(host._cpu_pressure({path}, 0.1), 0)
        with patch.object(host.time, "sleep", side_effect=lambda _: self.pressure_file(path, 1)), \
                patch.object(host.time, "monotonic_ns",
                             side_effect=[10_000_000_000, 10_100_000_000]):
            self.assertIsNone(host._cpu_pressure({path}, 0.1))
        path.write_text("some total=broken\n")
        self.assertIsNone(host._cpu_pressure({path}, 0.1))
        path.unlink()
        self.assertIsNone(host._cpu_pressure({path}, 0.1))

    def test_live_readings_include_host_and_scope_pressure_and_all_memory_caps(self):
        proc, cgroups = self.root / "proc", self.root / "cgroups"
        scope = cgroups / "acme.slice/fix-api.scope"
        scope.mkdir(parents=True)
        proc.mkdir()
        (proc / "meminfo").write_text("MemAvailable: 4710400 kB\nMemTotal: 8388608 kB\n")
        (proc / "loadavg").write_text("50 40 30 1/10 123\n")
        membership = self.root / "cgroup"
        membership.write_text("0::/acme.slice/fix-api.scope\n")
        for group, high, hard, used in ((scope, "max", 2300, 460),
                                        (scope.parent, "4600", 23000, 4140)):
            (group / "memory.high").write_text(
                high if high == "max" else str(int(high) * 1024 * 1024))
            (group / "memory.max").write_text(str(hard * 1024 * 1024))
            (group / "memory.current").write_text(str(used * 1024 * 1024))
            (group / "memory.stat").write_text("inactive_file 0\n")
        system = proc / "pressure/cpu"
        self.pressure_file(system, 100000)
        self.pressure_file(scope / "cpu.pressure", 200000)

        def advance(_delay):
            self.pressure_file(system, 100000)
            self.pressure_file(scope / "cpu.pressure", 205000)

        with patch.object(host, "PROC", proc), patch.object(host, "cpu_count", return_value=8), \
                patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 10_100_000_000 if sleep.called else 10_000_000_000):
            readings = host.host_readings(cgroup_file=membership, cgroup_root=cgroups,
                                          slice_dir=scope.parent, pressure_window=0.1,
                                          all_limits=True)
        self.assertAlmostEqual(readings["cpu_pressure"], 5)
        self.assertEqual(len(readings["unit_limits"]), 2)
        self.assertEqual(every_file.pool_limit(readings), 2)
        # Existing callers keep the nearest soft limit, rather than changing run admission.
        self.assertEqual(host._unit_memory_limits(membership, cgroups),
                         [(4140, 4600, 4140, "acme.slice", 0.0)])

    def test_injected_readings_bypass_every_real_host_read(self):
        with patch.dict(os.environ, {"AK_HOST_READINGS": '{"cpu_pressure": 12, "free_mb": 4600}'}), \
                patch.object(Path, "read_text", side_effect=AssertionError("real host read")), \
                patch.object(host.time, "sleep", side_effect=AssertionError("real sample")):
            readings = host.host_readings(slice_dir=lambda: self.fail("real cgroup"),
                                          pressure_window=0.1, all_limits=True)
        self.assertEqual(every_file.pool_limit(readings), 20)

    def test_memory_exhausted_during_pressure_sample_keeps_pool_serial(self):
        for case in ("cgroup", "host", "no_slice", "shared_window"):
            with self.subTest(case=case):
                proc = self.root / f"proc-{case}"
                cgroups = self.root / f"cgroups-{case}"
                part = cgroups / "acme.slice"
                worker = part / "check.scope"
                worker.mkdir(parents=True)
                proc.mkdir()
                member = proc / "cgroup"
                member.write_text("0::/acme.slice/check.scope\n")
                self.pressure_file(proc / "pressure/cpu" if case == "no_slice"
                                   else part / "cpu.pressure", 0)
                if case == "cgroup":
                    (part / "memory.max").write_text(str(2000 * 1024**2))
                    (part / "memory.stat").write_text("inactive_file 0\n")
                if case == "shared_window":
                    (part / "cpu.max").write_text("200000 100000\n")
                    for group in (cgroups, part):
                        (group / "cpu.stat").write_text("usage_usec 0\n")
                elapsed, sleeps = 0.0, []

                def state(free, used):
                    (proc / "meminfo").write_text(
                        f"MemTotal: 5120000 kB\nMemAvailable: {free * 1024} kB\n")
                    (part / "memory.current").write_text(str(used * 1024**2))

                def sleep(delay):
                    nonlocal elapsed
                    sleeps.append(delay)
                    elapsed += delay
                    if case == "shared_window":
                        (part / "cpu.stat").write_text(f"usage_usec {int(2 * delay * 1_000_000)}\n")
                        (cgroups / "cpu.stat").write_text(
                            f"usage_usec {int(3 * delay * 1_000_000)}\n")
                        self.pressure_file(part / "cpu.pressure", int(5 * delay * 10000))
                        state(2300, 300)
                    else:
                        state(2300 if case == "cgroup" else 150, 1950)

                state(4000 if case in ("cgroup", "shared_window") else 2300, 300)
                with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                        patch.object(host, "PROC", proc), \
                        patch.object(host, "cpu_count", return_value=8), \
                        patch.object(host.time, "sleep", side_effect=sleep), \
                        patch.object(host.time, "monotonic_ns",
                                     side_effect=lambda: round(elapsed * 1_000_000_000)):
                    readings = host.host_readings(
                        cgroup_file=member, cgroup_root=cgroups,
                        slice_dir=None if case == "no_slice" else part,
                        pressure_window=0.1, all_limits=True)
                self.assertEqual(sleeps, [0.1])
                self.assertAlmostEqual(elapsed, 0.1)
                self.assertEqual(every_file.pool_limit(readings), 1)
                if case == "shared_window":
                    self.assertAlmostEqual(readings["slice_cpu_used"], 2.0)
                    self.assertAlmostEqual(readings["outside_cpu_used"], 1.0)
                    self.assertAlmostEqual(readings["cpu_pressure"], 5.0)
                    self.assertAlmostEqual(readings["free_mb"], 2300.0)

    def test_pressure_read_delay_does_not_skew_cpu_quota_or_stalls(self):
        original_read = host._read_counter
        for target, delay_on_read, cores, stall_pct, want_pool in (
                ("cpu.pressure", 2, 2.0, 10.0, 1),
                ("cpu.pressure", 1, 1.5, 10.0, 20),
                ("cpu.stat", 2, 1.5, 10.0, 20)):
            with self.subTest(target=target, delay_on_read=delay_on_read, cores=cores):
                proc = self.root / f"proc-delay-{target}-{delay_on_read}"
                cgroups = self.root / f"cgroups-delay-{target}-{delay_on_read}"
                part = cgroups / "acme.slice"
                (part / "check.scope").mkdir(parents=True)
                proc.mkdir()
                (proc / "meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 4710400 kB\n")
                membership = proc / "cgroup"
                membership.write_text("0::/acme.slice/check.scope\n")
                (part / "cpu.max").write_text("200000 100000\n")
                now, reads = 0.0, 0

                def advance(seconds):
                    nonlocal now
                    now += seconds

                def read_counter(path, *args):
                    nonlocal reads
                    if path == part / target:
                        reads += 1
                        if reads == delay_on_read:
                            advance(0.05)
                    if path == part / "cpu.stat":
                        path.write_text(f"usage_usec {round(cores * now * 1_000_000)}\n")
                    if path == part / "cpu.pressure":
                        path.write_text(f"some avg10=0.00 total={round(stall_pct * now * 10000)}\n")
                    return original_read(path, *args)

                with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                        patch.object(host, "PROC", proc), \
                        patch.object(host, "cpu_count", return_value=8), \
                        patch.object(host, "_read_counter", read_counter), \
                        patch.object(host.time, "sleep", side_effect=advance), \
                        patch.object(host.time, "monotonic_ns",
                                     side_effect=lambda: round(now * 1_000_000_000)):
                    readings = host.host_readings(
                        cgroup_file=membership, cgroup_root=cgroups, slice_dir=part,
                        pressure_window=0.1, all_limits=True)
                self.assertAlmostEqual(readings["slice_cpu_used"], cores)
                self.assertAlmostEqual(readings["cpu_pressure"], stall_pct)
                self.assertEqual(every_file.pool_limit(readings), want_pool)

    def test_oversized_psi_total_leaves_cpu_pressure_unknown_and_keeps_other_readings(self):
        proc, group = self.root / "proc-big", self.root / "acme.slice"
        proc.mkdir()
        group.mkdir()
        (proc / "meminfo").write_text("MemTotal: 8192000 kB\nMemAvailable: 4096000 kB\n")
        membership = proc / "cgroup"
        membership.write_text("0::/acme.slice\n")
        (group / "cpu.stat").write_text("usage_usec 0\n")
        pressure = group / "cpu.pressure"
        pressure.write_text("some avg10=0.00 total=0\n")

        def advance(_):
            (group / "cpu.stat").write_text("usage_usec 2000000\n")
            pressure.write_text("some avg10=0.00 total=1" + "0" * 400 + "\n")

        with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                patch.object(host, "PROC", proc), \
                patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 11_000_000_000 if sleep.called else 10_000_000_000):
            readings = host.host_readings(cgroup_file=membership, cgroup_root=self.root,
                                          slice_dir=group, pressure_window=0.1)
        self.assertIsNone(readings["cpu_pressure"])
        self.assertAlmostEqual(readings["slice_cpu_used"], 2.0)
        self.assertAlmostEqual(readings["free_mb"], 4000.0)

        # A valid sibling pressure source still answers when another turns oversized.
        system = proc / "pressure/cpu"
        self.pressure_file(system, 100000)
        pressure.write_text("some avg10=0.00 total=0\n")

        def advance_mixed(_):
            self.pressure_file(system, 150000)
            pressure.write_text("some avg10=0.00 total=1" + "0" * 400 + "\n")

        with patch.object(host.time, "sleep", side_effect=advance_mixed) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 11_000_000_000 if sleep.called else 10_000_000_000):
            self.assertAlmostEqual(host._cpu_pressure({system, pressure}, 0.1), 5.0)

        # Only unsigned 64-bit PSI totals parse; overflowed or non-finite rates are skipped.
        pressure.write_text(f"some avg10=0.00 total={2 ** 64 - 1}\n")
        self.assertEqual(host._pressure_total(pressure), 2 ** 64 - 1)
        for bad in (-1, 2 ** 64, 10 ** 400):
            pressure.write_text(f"some avg10=0.00 total={bad}\n")
            self.assertIsNone(host._pressure_total(pressure))

        for total, ticks in ((10 ** 400, [10_000_000_000, 11_000_000_000]), (10 ** 15, [0.0, 1e-311])):
            counts = iter((0, total))
            def read(_path, *, stamped):
                stamped.append(host.time.monotonic_ns())
                return next(counts)

            with patch.object(host, "_pressure_total", read), patch.object(host.time, "sleep"), \
                    patch.object(host.time, "monotonic_ns", side_effect=ticks):
                self.assertIsNone(host._cpu_pressure({pressure}, 0.1))


if __name__ == "__main__":
    unittest.main()
