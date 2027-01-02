"""Non-finite CPU counters read as unavailable rather than holding runs or warning quiet seats.

Offline: temporary cgroup and proc trees, mocked slot/seat wiring, injected clocks and no real
seat warnings.
"""

import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, cores, front, gate, host, orch, record, watch  # noqa: E402
from agentkit.run import RUN_CPU_WEIGHT  # noqa: E402

BIG = "1" + "0" * 400
NONFINITE = (BIG, "inf", "-inf", "nan", "infinity")
PRESSURE = ("some avg10=0.00 avg60=0.00 avg300=0.00 total={some}\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total={full}\n")


def write_stat(group, usage):
    group.mkdir(parents=True, exist_ok=True)
    (group / "cpu.stat").write_text(f"usage_usec {usage}\nuser_usec 0\n")


def write_pressure(path, *, some=0, full=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PRESSURE.format(some=some, full=full))


class FiniteCpuCounter(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix=".ak-test-finite-cpu-", dir=REPO)))
        for target, name, value in (
                (config, "HOME", self.root), (config, "RUNS", self.root / "runs"),
                (record, "process_owner", lambda: {"pid": 1})):
            self.enterContext(patch.object(target, name, value))
        config.RUNS.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "AK_HOST_READINGS": "", "AK_MAX_RUNS": "1", "AK_MIN_FREE_MB": "3072"}))
        os.environ.pop("AK_MAX_LOAD", None)

    def _host_tree(self):
        proc, cg = self.root / "proc", self.root / "cg"
        for path in (proc, cg):
            shutil.rmtree(path, ignore_errors=True)
        parent = cg / "agentkit.slice"
        runs = parent / "agentkit-runs.slice"
        run_ok = runs / "agentkit-run-fix-api.scope"
        run_bad = runs / "agentkit-run-add-retry.scope"
        lander = runs / "agentkit-lander-acme-1.scope"
        # Both runs weigh what they do where systemd refuses idle.
        for scope, weight in ((run_ok, RUN_CPU_WEIGHT), (run_bad, RUN_CPU_WEIGHT), (lander, host.CPU_WEIGHT_MAX)):
            scope.mkdir(parents=True)
            (scope / "cpu.weight").write_text(f"{weight}\n")
        for group in (cg, parent, runs, run_ok, run_bad, lander):
            write_stat(group, 0)
            write_pressure(group / "cpu.pressure")
        proc.mkdir(parents=True)
        (proc / "meminfo").write_text("MemTotal: 16777216 kB\nMemAvailable: 4194304 kB\n")
        (proc / "loadavg").write_text("1.00 1.00 1.00 1/10 123\n")
        membership = proc / "cgroup"
        membership.write_text("0::/agentkit.slice/agentkit-runs.slice/agentkit-run-fix-api.scope\n")
        write_pressure(proc / "pressure/cpu", some=100_000)
        return proc, cg, parent, runs, run_ok, run_bad, membership

    def _sample_host(self, proc, cg, parent, runs, membership, advance, *,
                     pressure_window=None):
        with patch.object(host, "PROC", proc), patch.object(host, "cpu_count", return_value=8), \
                patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 101_000_000_000 if sleep.called else 100_000_000_000):
            return host.host_readings(
                cgroup_file=membership, cgroup_root=cg, slice_dir=parent, cpu_dir=runs,
                pressure_window=pressure_window)

    def test_nonfinite_full_stall_does_not_hold_a_healthy_run_and_keeps_valid_readings(self):
        for bad in NONFINITE:
            with self.subTest(bad=bad):
                proc, cg, parent, runs, run_ok, run_bad, membership = self._host_tree()
                (config.RUNS / ".slots.queue").unlink(missing_ok=True)

                def advance(_delay):
                    for group, used in ((cg, 4_000_000), (parent, 3_000_000), (runs, 2_000_000),
                                        (run_ok, 1_000_000), (run_bad, 1_000_000)):
                        write_stat(group, used)
                    write_pressure(run_ok / "cpu.pressure", full=500_000)
                    write_pressure(run_bad / "cpu.pressure", full=bad)
                    write_pressure(proc / "pressure/cpu", some=150_000)

                readings = self._sample_host(
                    proc, cg, parent, runs, membership, advance,
                    pressure_window=0.1)
                self.assertEqual((readings["building_cpu_used"], readings["building_cpu_waited"],
                                  readings["slice_cpu_used"], readings["outside_cpu_used"],
                                  readings["free_mb"], readings["cpu_pressure"]),
                                 (None, None, 2.0, 1.0, 4096.0, 5.0))

                # Drive an ordinary gate decision end-to-end through _run_readings.
                proc, cg, parent, runs, run_ok, run_bad, membership = self._host_tree()
                state = {"run_id": "r", "run_depth": 0}
                with patch.object(host, "PROC", proc), patch.object(host, "OWN_CGROUP", membership), \
                        patch.object(host, "CGROUP_ROOT", cg), \
                        patch.object(host, "cpu_count", return_value=8), \
                        patch.object(orch, "slice_cgroup", return_value=parent), \
                        patch.object(orch, "run_slice_cgroup", return_value=runs), \
                        patch.object(host.time, "sleep", side_effect=advance) as sleep, \
                        patch.object(host.time, "monotonic_ns",
                                     side_effect=lambda: 101_000_000_000 if sleep.called else 100_000_000_000), \
                        patch.object(gate.time, "time", return_value=1_800_000_000.0):
                    self.assertTrue(gate.claim_slot(state), state)
                self.assertEqual((state["state"], "slot_wait_kind" in state), ("running", False))

        # Control: a finite full stall exceeding running CPU still holds on CPU.
        proc, cg, parent, runs, run_ok, run_bad, membership = self._host_tree()
        (config.RUNS / ".slots.queue").unlink(missing_ok=True)

        def starved(_delay):
            for group, used in ((cg, 4_000_000), (parent, 3_000_000), (runs, 2_000_000),
                                (run_ok, 1_000_000), (run_bad, 1_000_000)):
                write_stat(group, used)
            for scope in (run_ok, run_bad):
                write_pressure(scope / "cpu.pressure", full=2_000_000)

        readings = self._sample_host(proc, cg, parent, runs, membership, starved)
        self.assertEqual((readings["building_cpu_used"], readings["building_cpu_waited"]), (2.0, 4.0))
        state = {"run_id": "r-starved", "run_depth": 0}
        with patch.object(gate.time, "time", return_value=1_800_000_000.0):
            self.assertFalse(gate.claim_slot(state, readings=readings))
        self.assertEqual(state["slot_wait_kind"], "cpu")

    def test_good_and_malformed_usage_usec_and_legacy_values_across_mixed_groups(self):
        cg = self.root / "mixed"
        exact, legacy, bad_start, bad_end, bad_full = (
            cg / name for name in ("exact", "legacy", "bad-start", "bad-end", "bad-full"))
        peer_ok, peer_bad = cg / "peer-ok", cg / "peer-bad"

        for bad in NONFINITE:
            write_stat(bad_end, bad)
            write_pressure(bad_full / "cpu.pressure", some=bad, full=bad)
            self.assertEqual(host._usec_read(bad_end), (None, None))
            self.assertEqual(host._usec_read(bad_full / "cpu.pressure"), (None, None))
            self.assertEqual(host._usec_read(bad_full / "cpu.pressure", "some"), (None, None))
        for body, want in (("usage_usec 2e6\n", 2e6), ("usage_usec -2000000\n", -2e6),
                           ("usage_usec 2_000_000\n", 2e6), (f"usage_usec {2 ** 64}\n", float(2 ** 64)),
                           (f"usage_usec {'0' * 5000}1\n", 1.0), ("usage_usec 1e-400\n", 0.0)):
            legacy.mkdir(parents=True, exist_ok=True)
            (legacy / "cpu.stat").write_text(body)
            self.assertEqual(host._usec_read(legacy), (want, None))
            self.assertEqual(host._usec_read(legacy, stamped=[]), (want, None))
        write_stat(exact, 2_000_000)
        self.assertEqual(host._usec_read(exact), (2_000_000.0, 2_000_000))

        # Mixed healthy exact, finite legacy and broken groups in one sample window.
        write_stat(exact, 0)
        (legacy / "cpu.stat").write_text("usage_usec 2e6\n")
        write_stat(bad_start, "nan")
        write_stat(bad_end, 0)
        write_pressure(bad_full / "cpu.pressure", full=0)
        write_pressure(peer_ok, some=100_000)
        write_pressure(peer_bad, some=0)

        def step(_delay):
            write_stat(exact, 2_000_000)
            (legacy / "cpu.stat").write_text("usage_usec 4e6\n")
            write_stat(bad_start, 2_000_000)
            write_stat(bad_end, BIG)
            write_pressure(bad_full / "cpu.pressure", full="inf")
            write_pressure(peer_ok, some=150_000)
            write_pressure(peer_bad, some=BIG)

        with patch.object(host.time, "sleep", side_effect=step) as sleep, \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 11_000_000_000 if sleep.called else 10_000_000_000):
            rates, stalled = host._sample_cpu(
                [exact, legacy, bad_start, bad_end, bad_full / "cpu.pressure"],
                [peer_ok, peer_bad], delay=0.1)
        self.assertEqual((rates, rates.steady), ({exact: 2.0, legacy: 2.0}, {exact}))
        self.assertAlmostEqual(stalled, 5.0)

        # Overflow during division over a tiny elapsed interval or extreme integer delta is omitted;
        # a finite backward reset across extreme values still reads as 0.0 (unsteady) and keeps a peer CPU hold.
        write_stat(exact, 0)
        with patch.object(host.time, "sleep", side_effect=lambda _: write_stat(exact, 10 ** 15)), \
                patch.object(host.time, "monotonic_ns", side_effect=[0.0, 1e-311]):
            rates = host._cpu_rates([exact], delay=0.1)
        self.assertEqual((rates, rates.steady), ({}, set()))
        huge = "1" + "0" * 308
        write_stat(legacy, f"-{huge}")
        with patch.object(host.time, "sleep", side_effect=lambda _: write_stat(legacy, huge)), \
                patch.object(host.time, "monotonic_ns", side_effect=[0, 1_000_000_000]):
            rates = host._cpu_rates([legacy], delay=0.1)
        self.assertEqual((rates, rates.steady), ({}, set()))
        for before, after in ((("1e308", 0), ("-1e308", 0)), ((0, "1e308"), (0, "-1e308"))):
            proc, hcg, parent, runs, run_ok, run_bad, membership = self._host_tree()
            write_stat(run_bad, before[0])
            write_pressure(run_bad / "cpu.pressure", full=before[1])
            def reset_step(_, after=after, run_ok=run_ok, run_bad=run_bad):
                write_stat(run_ok, 100_000)
                write_pressure(run_ok / "cpu.pressure", full=300_000)
                write_stat(run_bad, after[0])
                write_pressure(run_bad / "cpu.pressure", full=after[1])
            r = self._sample_host(proc, hcg, parent, runs, membership, reset_step)
            self.assertEqual((r["building_cpu_used"], r["building_cpu_waited"],
                              gate._starved_reason(r)[1]), (0.1, 0.3, "cpu"))

        # Broken slice usage_usec leaves slice_cpu_used unavailable while sibling readings work.
        proc, hcg, parent, runs, run_ok, run_bad, membership = self._host_tree()

        def bad_slice(_delay):
            for group, used in ((hcg, 4_000_000), (parent, 3_000_000), (runs, BIG),
                                (run_ok, 1_000_000), (run_bad, 1_000_000)):
                write_stat(group, used)
            write_pressure(run_ok / "cpu.pressure", full=200_000)
            write_pressure(run_bad / "cpu.pressure", full=300_000)

        readings = self._sample_host(proc, hcg, parent, runs, membership, bad_slice)
        self.assertIsNone(readings["slice_cpu_used"])
        self.assertEqual((readings["outside_cpu_used"], readings["building_cpu_used"],
                          readings["building_cpu_waited"], readings["free_mb"]),
                         (1.0, 2.0, 0.5, 4096.0))

    def test_cpu_held_usec_and_seat_warning_ignore_malformed_counters_and_keep_healthy_seats(self):
        seats = self.root / "seats"
        quiet_big, quiet_nan, quiet_inf, bad_stat, quiet_ok, busy_ok = (
            seats / f"agentkit-seat-acme-{tag}-{idx}111aaaa.scope"
            for idx, tag in enumerate(("big", "nan", "inf", "bad", "ok", "busy"), 1))
        scopes = {quiet_big: "acme-big", quiet_nan: "acme-nan", quiet_inf: "acme-inf",
                  bad_stat: "acme-bad", quiet_ok: "acme-ok", busy_ok: "acme-busy"}

        write_stat(busy_ok, 12_000_000)
        write_pressure(busy_ok / "cpu.pressure", some=7_000_000)
        self.assertEqual(host.cpu_held_usec(busy_ok), 19_000_000.0)
        for bad in NONFINITE:
            write_stat(quiet_big, 12_000_000)
            write_pressure(quiet_big / "cpu.pressure", some=bad)
            self.assertEqual(host.cpu_held_usec(quiet_big), 12_000_000.0)
            write_stat(bad_stat, bad)
            write_pressure(bad_stat / "cpu.pressure", some=7_000_000)
            self.assertIsNone(host.cpu_held_usec(bad_stat))
        for used, some in (("1e308", "1e308"), ("1" + "0" * 308, "1" + "0" * 308)):
            write_stat(bad_stat, used)
            write_pressure(bad_stat / "cpu.pressure", some=some)
            self.assertIsNone(host.cpu_held_usec(bad_stat))
        write_stat(busy_ok, 2 ** 53)
        write_pressure(busy_ok / "cpu.pressure", some=1)
        self.assertEqual(host.cpu_held_usec(busy_ok), 2 ** 53 + 1)

        clock = self.root / "cores-clock"
        state, logs, owed = {}, [], []
        tick_data = [
            (100, {s: (0, 0) for s in scopes}),
            (280, {quiet_big: (0, BIG), quiet_nan: (0, "nan"), quiet_inf: (0, "inf"),
                   bad_stat: (BIG, 0), quiet_ok: (10_000_000, 0), busy_ok: (81_000_000, 27_000_000)}),
            (460, {quiet_big: (0, BIG), quiet_nan: (0, "nan"), quiet_inf: (0, "inf"),
                   bad_stat: ("inf", 0), quiet_ok: (20_000_000, 0), busy_ok: (162_000_000, 54_000_000)}),
        ]
        with patch.dict(os.environ, {"AK_CORES_CLOCK": str(clock)}), \
                patch.object(front, "scopes", return_value=scopes), \
                patch.object(front, "seat_now", side_effect=lambda name: name), \
                patch.object(host, "cpu_ticks", return_value={"42 1": (100, 0, 1)}), \
                patch.object(host, "command", return_value="acme-spin"), \
                patch.object(watch, "seat_read", return_value={}), \
                patch.object(watch, "owe_line",
                             side_effect=lambda name, _run, payload: owed.append((name, payload))):
            for now, entries in tick_data:
                clock.write_text(f"{now}\n")
                for scope, (used, waited) in entries.items():
                    write_stat(scope, used)
                    write_pressure(scope / "cpu.pressure", some=waited)
                cores.tell(state, logs.append)

        self.assertEqual([name for name, _ in owed], ["acme-busy"])
        self.assertIn("0.6 CPU cores", owed[0][1]["line"])
        self.assertEqual(len(logs), 1)
        self.assertTrue(all(math.isfinite(seen["held"]) for seen in state["seat_cores"].values()))
        for quiet in (quiet_big, quiet_nan, quiet_inf):
            self.assertEqual(state["seat_cores"][quiet.name]["held"], 0.0)
            self.assertNotIn("since", state["seat_cores"][quiet.name])
        self.assertNotIn(bad_stat.name, state["seat_cores"])

        # Legacy decimal integers spanning ±10^308 across ticks must not raise OverflowError and
        # abort warnings for healthy seats behind them.
        span_state, span_owed = {}, []
        with patch.dict(os.environ, {"AK_CORES_CLOCK": str(clock)}), \
                patch.object(front, "scopes", return_value={bad_stat: "acme-bad", busy_ok: "acme-busy"}), \
                patch.object(front, "seat_now", side_effect=lambda name: name), \
                patch.object(host, "cpu_ticks", return_value={}), \
                patch.object(watch, "seat_read", return_value={}), \
                patch.object(watch, "owe_line",
                             side_effect=lambda name, _run, _payload: span_owed.append(name)):
            for tick, bad_usage in enumerate((-(10 ** 308), 0, 10 ** 308)):
                clock.write_text(f"{100 + 180 * tick}\n")
                write_stat(bad_stat, bad_usage)
                (bad_stat / "cpu.pressure").unlink(missing_ok=True)
                write_stat(busy_ok, tick * 180_000_000)
                (busy_ok / "cpu.pressure").unlink(missing_ok=True)
                cores.tell(span_state, lambda _line: None)
        self.assertIn("acme-busy", span_owed)

    def test_only_a_job_is_told_by_what_it_spent_since_the_last_reading(self):
        proc, scope = self.root / "proc", self.root / "seats/agentkit-seat-acme-0000cccc.scope"
        clock = self.root / "cores-clock"
        wrapper, claude = ["python3", "tools/idle-compact.py", "--", "claude"], ["claude"]
        npm = ["node", "--no-warnings", "--", "/opt/node_modules/@anthropic-ai/claude-code/cli.js"]
        poll, build = ["python3", "/opt/claude tools/acme-poll.py"], ["python3", "acme-build.py"]
        codex, spin = ["node", "/opt/bin/codex"], 18_000
        # each process: its parent, its words, and by each tick what it and its ended children spent
        cases = {
            "npm": ([(1, npm, [0, 540, 1080], [0] * 3)], None),
            "spaces": ([(1, ["/opt/Acme Tools/bin/claude"], [0, 540, 1080], [0] * 3)], None),
            "wrapper": ([(1, wrapper, [0, 10, 20], [0, 600, 1200]),
                         (101, claude, [0, 540, 1080], [0] * 3)], None),
            "shim": ([(1, ["python3", "tools/idle-compact.py", "--", "codex"], [0] * 3, [0] * 3),
                      (101, ["python3", "tools/codex-seat.py", "--", "codex"], [0] * 3, [0] * 3),
                      (102, codex, [0] * 3, [0] * 3),
                      (103, ["/opt/vendor/codex"], [0, 540, 1080], [0] * 3)], None),
            "poller": ([(1, claude, [0] * 3, [0] * 3), (101, poll, [0, spin, 2 * spin], [0] * 3)], poll),
            "harness job": ([(1, wrapper, [0] * 3, [0] * 3), (101, claude, [0, 100, 200], [0] * 3),
                             (102, ["bash", "run-check.sh"], [0] * 3, [0] * 3),
                             (103, ["codex", "exec", "check"], [0, spin, 2 * spin], [0] * 3)],
                            ["codex", "exec", "check"]),
            # a build over by the last tick reaches the shell that waited for it whole
            "reaped": ([(1, claude, [0, 100, 200], [0] * 3),
                        (101, ["bash", "run-build.sh"], [0] * 3, [0, 0, 24_000]),
                        (101, poll, [0, spin, 2 * spin], [0] * 3),
                        (102, build, [24_000, 24_000, None], [0] * 3)], poll),
            # and takes nothing from a loop beside it
            "reaped beside": ([(1, claude, [0, 300, 600], [0] * 3),
                               (101, ["bash", "acme-loop.sh"], [0, 100, 200], [0, 17_600, 35_200]),
                               (101, ["bash", "run-build.sh"], [0] * 3, [0, 0, 17_600]),
                               (103, build, [17_600, 17_600, None], [0] * 3)], ["bash", "acme-loop.sh"]),
            "upgrade": ([(1, claude, [0, 100, 200], [0] * 3),
                         (101, ["bash", "run-build.sh"], [0] * 3, [90_000] * 3),
                         (101, poll, [0, spin, 2 * spin], [0] * 3)], poll),
            "loop": ([(1, claude, [0, 540, 1080], [0] * 3),
                      (101, ["bash", "acme-loop.sh"], [0] * 3, [0, spin, 2 * spin])],
                     ["bash", "acme-loop.sh"]),
        }
        for case, (processes, told) in cases.items():
            state, owed = {}, []
            wrap = 1000 if case == "shim" else 0    # each child a lower pid than its parent's
            with self.subTest(case), patch.object(host, "PROC", proc), \
                    patch.dict(os.environ, {"AK_CORES_CLOCK": str(clock), "AK_CGROUP_ROOT": str(self.root)}), \
                    patch.object(front, "scopes", return_value={scope: "acme"}), \
                    patch.object(front, "seat_now", side_effect=lambda name: name), \
                    patch.object(watch, "seat_read", return_value={}), \
                    patch.object(watch, "owe_line",
                                 side_effect=lambda _name, _run, payload: owed.append(payload["line"])):
                for tick in range(3):
                    clock.write_text(f"{10_000 + 180 * tick}\n")
                    write_stat(scope, tick * 180_000_000)
                    alive = []
                    for pid, (parent, words, own, theirs) in enumerate(processes, 101):
                        pid, parent = (abs(n - wrap) if n > 1 else n for n in (pid, parent))
                        if own[tick] is None:
                            continue
                        alive.append(pid)
                        (proc / str(pid)).mkdir(parents=True, exist_ok=True)
                        (proc / str(pid) / "cmdline").write_text("\0".join(words) + "\0")
                        (proc / str(pid) / "stat").write_text(" ".join(map(str, (
                            pid, "(acme)", "S", parent, *[0] * 9, own[tick], 0, theirs[tick], 0,
                            20, 0, 1, 0, 100, *[0] * 30))))
                    (scope / "cgroup.procs").write_text("\n".join(map(str, alive)))
                    cores.tell(state, lambda _line: None)
                    if case == "upgrade":       # as an older watcher saved it
                        state["seat_cores"][scope.name].pop("theirs", None)
                        state["seat_cores"][scope.name].pop("parents", None)
                self.assertEqual([f"`{' '.join(told)}`" in line for line in owed],
                                 [True] if told else [], owed)

    def test_a_nonfinite_reading_an_older_watcher_saved_starts_a_fresh_measurement(self):
        seats, clock = self.root / "seats", self.root / "cores-clock"
        steady = seats / "agentkit-seat-acme-steady-0000aaaa.scope"
        saved = {"at": 280, "held": 0, "since": 100, "since_held": 0, "told": None, "ticks": {}}
        told = dict(saved, told=280)
        legacy = seats / "agentkit-seat-acme-legacy-0000bbbb.scope"
        scopes = {steady: "acme-steady", legacy: "acme-legacy"}
        readings = {steady.name: saved, legacy.name: dict(told)}
        del readings[legacy.name]["since_held"]
        for key in ("at", "held", "since", "since_held"):
            for idx, bad in enumerate((math.nan, math.inf, -math.inf), 1):
                scope = seats / f"agentkit-seat-acme-{key}-{idx}111aaaa.scope"
                scopes[scope], readings[scope.name] = f"acme-{key}", dict(told, **{key: bad})
        for scope in scopes:
            write_stat(scope, 100_000_000)
            write_pressure(scope / "cpu.pressure")
        clock.write_text("460\n")
        owed = []
        with patch.dict(os.environ, {"AK_CORES_CLOCK": str(clock)}), \
                patch.object(watch, "state_path", return_value=self.root / "watch.json"), \
                patch.object(front, "scopes", return_value=scopes), \
                patch.object(front, "seat_now", side_effect=lambda name: name), \
                patch.object(host, "cpu_ticks", return_value={}), \
                patch.object(watch, "seat_read", return_value={}), \
                patch.object(watch, "owe_line",
                             side_effect=lambda name, _run, _payload: owed.append(name)):
            watch._write_state({"seat_cores": readings})
            state = watch.load_state()
            cores.tell(state, lambda _line: None)

        self.assertEqual(owed, ["acme-steady"])
        for scope, name in scopes.items():
            seen = state["seat_cores"][scope.name]
            if name in ("acme-at", "acme-held"):
                self.assertEqual(seen, {"at": 460, "held": 100_000_000.0}, scope.name)
            elif name != "acme-steady":
                # a streak saved before 18 Nov 2026 keeps the line it earned
                self.assertEqual((seen["since"], seen["since_held"], seen["told"]),
                                 (280, 0, 280 if name == "acme-legacy" else None), scope.name)


if __name__ == "__main__":
    unittest.main()
