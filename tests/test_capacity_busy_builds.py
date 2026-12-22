"""Busy lower-weight builds borrow from a high-priority landing line even with no run queued.
Offline: temporary HOME/RUNS/cgroups, fake /proc, injected clock, no archive scan or extra sample."""

from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_capacity_shared_demand as shared
from agentkit import config, gate, host

SUITE, COST = shared.SUITE, shared.COST


def expected_no_head(eff, *, check, seats, run, wait, cost=1.0, held=0):
    free, other, cap = eff - check, run + wait + seats, 0.90 * eff
    if check > 0 and wait > run and (d := check + other) > cap and not math.isclose(d, cap, rel_tol=1e-12):
        base = 0.70 * eff
        free = min(free, base + max(0.0, cap - base - other) - check)
    more = max(0, min(gate._fits(free, cost), gate._fits(eff, cost) - held))
    return max(0, max(1, held + more) - held)


class BusyBuildsSharedDemand(shared.SharedDemandAdmission):
    def setUp(self):
        super().setUp()
        self.affinity = set(range(1024))
        (self.proc / "meminfo").write_text("MemTotal: 134217728 kB\nMemAvailable: 134217728 kB\n")

    def clear_locks(self):
        for p in config.RUNS.glob(".heavy-*.lock"):
            p.unlink(missing_ok=True)

    def test_age_splits_pinned_when_both_queues_have_work(self):
        for label, want, o in (
                ("age-equal-20", 9, dict(run=6, wait=4)), ("age-older-check-20", 14, dict(since=700, q_at=980, run=6, wait=4)),
                ("age-older-run-20", 4, dict(since=980, q_at=700, run=10, wait=5)), ("age-older-check-lend", 4, dict(since=700, q_at=980, check=12, run=1, wait=1)),
                ("age-older-run-busy", 1, dict(since=980, q_at=700, check=11, seats=1, run=1, wait=6)), ("age-equal-busy", 4, dict(check=5, seats=1, run=1, wait=12))):
            with self.subTest(label):
                self.cpus, self.cost, self.samples = 20, COST, 0
                self.write_waiter(queued_at=o.pop("q_at", 900))
                self.set_rates(**{k: v for k, v in o.items() if k != "since"})
                self.assertEqual((self.slots(since=o.get("since", 900)), self.samples), (want, 1))

    def test_real_counter_window_busy_builds_and_ceilings(self):
        (config.RUNS / ".slots.queue").unlink(missing_ok=True)
        for label, want, o in (
                ("worked-20-wait-6", 3, dict(check=11, seats=1, run=1, wait=6)), ("worked-20-wait-5-exact-90", 9, dict(check=11, seats=1, run=1, wait=5)),
                ("seats-zero-exact-90", 9, dict(check=11, seats=0, run=1, wait=6)),
                ("worked-20-held-11-wait-6", 3, dict(held=11, check=11, seats=1, run=1, wait=6)), ("worked-20-held-11-wait-5", 9, dict(held=11, check=11, seats=1, run=1, wait=5)),
                ("no-check-use-burst", 20, dict(check=0, seats=1, run=5, wait=15)), ("wait-equals-run", 9, dict(check=11, seats=1, run=4, wait=4)),
                ("wait-below-run", 9, dict(check=11, seats=1, run=5, wait=4)), ("demand-below-90", 12, dict(check=8, seats=0, run=2, wait=7)),
                ("zero-build-use-starved", 3, dict(check=11, seats=1, run=0, wait=7)), ("unused-20-pct-over-90", 0, dict(held=16, check=16, run=1, wait=2)),
                ("unused-20-pct-exact-90", 5, dict(held=15, check=15, run=1, wait=2)), ("one-cpu-starved", 2, dict(cpus=1, cost=(0.2, 410), check=0.3, run=0.2, wait=0.5)),
                ("one-cpu-exact-90-float", 3, dict(cpus=1, cost=(0.2, 410), check=0.3, run=0.2, wait=0.4)), ("two-cpu-exact-90-float", 9, dict(cpus=2, cost=(0.2, 410), check=0.1, run=0.1, wait=1.6)),
                ("four-cpu-starved", 1, dict(cpus=4, cost=(0.5, 410), check=2.0, seats=0.5, run=0.5, wait=1.0)), ("sixty-four-cpu-starved", 9, dict(cpus=64, check=35, seats=4, run=5, wait=15)),
                ("max-128-cpu-starved", 19, dict(cpus=128, check=70, seats=6, run=10, wait=30)), ("max-128-cpu-exact-90", 58, dict(cpus=128, check=70, seats=6, run=10, wait=29.2)),
                ("quota-10-starved", 2, dict(cmax="1000000 100000\n", check=5, seats=0.5, run=1, wait=3)), ("quota-10-exact-90", 5, dict(cmax="1000000 100000\n", check=5, seats=0.5, run=1, wait=2.5)),
                ("cpuset-10-starved", 2, dict(cset="0-9\n", check=5, seats=0.5, run=1, wait=3)), ("outside-4-effective-16", 3, dict(check=8, seats=1, run=1, wait=5, outside=4)),
                ("outside-4-exact-90", 8, dict(check=8, seats=1, run=1, wait=4.4, outside=4))):
            with self.subTest(label):
                self.clear_locks()
                self.cpus, self.cost, self.samples, held_n = o.pop("cpus", 20), o.pop("cost", COST), 0, o.pop("held", 0)
                for fname, key in (("cpu.max", "cmax"), ("cpuset.cpus.effective", "cset")):
                    (self.runs_dir / fname).unlink(missing_ok=True) if (t := o.pop(key, None)) is None else (self.runs_dir / fname).write_text(t)
                self.set_rates(**o)
                with self.others(held_n) if held_n else ExitStack():
                    self.assertEqual((self.slots(since=900.0), self.samples), (want, 1))

    def test_counter_window_90_percent_boundary_and_one_microsecond_above(self):
        (config.RUNS / ".slots.queue").unlink(missing_ok=True)
        for days, ns, window_us, cpus, quota, outside, check, seats, run, wait, at, above in (
                (1, 0, 102_000, 20, None, 0, 11, 1, 1, 5, 9, 3),
                (365, 0, 100_002, 64, None, 44, 10.5, 1.5, 1, 5, 9, 3),
                (365, 0, 104_000, 128, None, 0, 70.5, 6, 10, 28.7, 57, 19),
                (1, 0, 250_000, 128, None, 0, 70.5, 6, 10, 28.7, 57, 19),
                (1, 0, 1_000_000, 128, 20, 100, 11, 1, 1, 5, 9, 3),
                (200, 95, 100_056, 32, 20, 0, 10.5, 1.5, 1, 5, 9, 3),
                (200, 95, 500_002, 128, None, 108, 10.5 + 1 / 500_002, 1.5 - 1 / 500_002, 1, 5, 9, 3),
                (1, 0, 500_000, 128, None, 108, 10.5, 1.5, 1, 5, 9, 3),
                (200, 95, 100_500, 1024, None, 1004, 11, 1, 1, 5, 9, 3),
                (365, 0, 100_002, 1024, None, 1004, 10.5, 1.5, 1, 5, 9, 3)):
            start = days * 86_400 * 1_000_000_000 + ns
            (self.runs_dir / "cpu.max").write_text(f"{quota * 100_000 if quota else 'max'} 100000\n")
            for extra, want in ((0, at), (1, above)):
                with self.subTest(days=days, window_us=window_us, cpus=cpus, outside=outside, extra=extra):
                    self.cpus, self.samples = cpus, 0
                    self.set_rates(check=check, seats=seats, run=run, wait=wait + extra / window_us, outside=outside)
                    with patch.object(host.time, "sleep",
                                      side_effect=lambda _, w=window_us: self._advance(w / 1e6)) as sleep, \
                            patch.object(host.time, "monotonic_ns",
                                         side_effect=lambda: start + (window_us * 1000 if sleep.called else 0)):
                        self.assertEqual((self.slots(), self.samples), (want, 1))
        # Multi-scope counter windows: subtraction residual on zero check use and summed equal run/wait stay ordinary.
        (self.runs_dir / "cpu.max").unlink(missing_ok=True)
        (b := self.runs_dir / "run2.scope").mkdir()
        (b / "cpu.weight").write_text("40\n")
        for label, check_us, seats_us, wait_a, wait_b, want in (
                ("zero-check-residual", 0, 1_850_000, 80_000, 40_000, 20),
                ("one-us-check-real", 1, 1_850_000, 80_000, 40_000, 13),
                ("equal-run-wait-sum", 1_100_000, 600_000, 40_000, 59_999, 9),
                ("one-us-more-wait-sum", 1_100_000, 600_000, 40_000, 60_000, 3)):
            with self.subTest(label):
                self.cpus, self.samples = 20, 0
                self.set_rates(check=check_us / 100_000, run=99_999 / 100_000, wait=wait_a / 100_000, seats=seats_us / 100_000)
                for path, usec in ((self.run_scope, 20_000), (b, 79_999), (b / "cpu.pressure", wait_b)):
                    self.rates[path], self.totals[path] = usec / 100_000, 0.0
                self._advance(0.0)
                self.assertEqual((self.slots(), self.samples), (want, 1))

    def test_future_grants_only_cold_start_nonlanding_and_untrusted_heads(self):
        self.clear_locks()
        (q := config.RUNS / ".slots.queue").unlink(missing_ok=True)
        # Only future grants: initial burst keeps held slots; later grants add 3 (to 14), 0 at/over cap, then 6 when relaxed.
        self.set_rates(check=0.0, seats=1.0, run=1.0, wait=6.0)
        with self.hold(since=900.0) as held:
            self.assertEqual(len(held.slots), 20)
            held.shed(11)
            self.set_rates(check=11.0, seats=1.0, run=1.0, wait=6.0)
            held.slots += (added := held.more(held.slots, 0, COST)[0])
            self.set_rates(check=14.0, seats=1.0, run=1.0, wait=6.0)
            at_cap = held.more(held.slots, 0, COST)[0]
            self.set_rates(check=16.0, seats=1.0, run=1.0, wait=6.0)
            over_cap = held.more(held.slots, 0, COST)[0]
            self.set_rates(check=11.0, seats=1.0, run=1.0, wait=5.0)
            held.slots += (relaxed := held.more(held.slots, 0, COST)[0])
            self.assertEqual((len(added), len(at_cap), len(over_cap), len(relaxed), len(held.slots)), (3, 0, 0, 6, 20))
        # Cold-start progress: 0 held still grants 1 even above 70%, while a second check beside held gets 0.
        self.set_rates(check=16.0, seats=1.0, run=1.0, wait=6.0)
        self.assertEqual(self.slots(since=900.0), 1)
        with self.others(16):
            self.assertEqual(self.slots(since=900.0), 0)
        # Untrusted head receipts never invent an age or trust a stale receipt: fall back to 70% when starved, 9 at 90%.
        self.set_rates(check=11.0, seats=1.0, run=1.0, wait=6.0)
        self.write_waiter(queued_at=700.0)
        with self.others(11):
            self.assertEqual(self.slots(since=980.0), 0)
            for setup in (lambda: q.unlink(missing_ok=True), lambda: self.write_waiter(queue=[]),
                          lambda: self.write_waiter(queued_at=700.0, at=800.0, since=790.0),
                          lambda: self.write_waiter(queued_at=700.0, state="running", slot_waiting=False),
                          lambda: q.write_text("{"), lambda: (q.unlink(missing_ok=True), os.mkfifo(q))):
                setup()
                self.assertEqual(self.slots(since=980.0), 3)
            self.set_rates(check=11.0, seats=1.0, run=1.0, wait=5.0)
            for setup in (lambda: self.write_waiter(queued_at=700.0, at=800.0, since=790.0),
                          lambda: self.write_waiter(queued_at=700.0, state="running", slot_waiting=False)):
                setup()
                self.assertEqual(self.slots(since=980.0), 9)
        # Nonlanding, fork landing (run_dir), non-top-weight, and existing capacity checks stay intact.
        q.unlink(missing_ok=True)
        self.set_rates(check=11.0, seats=1.0, run=1.0, wait=6.0)
        (lrun := config.RUNS / "landrun").mkdir()
        (lrun / "run.json").write_text(json.dumps({"run_id": "landrun", "repo": str(self.repo), "landing": True}))
        (lrun / "landing_since").write_text("900.0")
        with patch.object(gate, "_gate_waiter_before", return_value=False):
            ordinary = (gate.places(*COST), gate.fits_whole(SUITE, self.repo), gate.derived_heavy_limit(running=0, job_cpus=1.0),
                        gate.whole_checks_that_fit(), "heavy suites: 11" in gate.host_status_line(),
                        self.slots(landing=False), self.slots(run_dir=lrun))
        self.assertEqual(ordinary, (9, False, 8, 11, True, 9, 9))
        self.affinity = {0, 1}
        aff, self.affinity = self.slots(since=900.0), set(range(1024))
        (self.proc / "meminfo").write_text("MemTotal: 10240000 kB\nMemAvailable: 2867200 kB\n")
        mem = self.slots(since=900.0)
        (self.proc / "meminfo").write_text("MemTotal: 134217728 kB\nMemAvailable: 134217728 kB\n")
        (self.worker_dir / "cpu.weight").write_text("40\n")
        low_weight = self.slots(since=900.0)
        (self.worker_dir / "cpu.weight").write_text(f"{host.CPU_WEIGHT_MAX}\n")
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 2\n")
        with self.others(1):
            self.assertEqual((aff, mem, low_weight, self.slots("true", since=900.0)), (2, 1, 8, 1))

    def test_injected_grants_scale_ceilings_and_missing_data(self):
        (config.RUNS / ".slots.queue").unlink(missing_ok=True)
        checked = 0
        # 500+ injected real grants spanning 1..128 CPUs, effective ceilings, piece costs and demand profiles.
        for cpus, quota, outside, cost in (
                (1, None, 0, 0.2), (2, None, 0, 0.5), (4, None, 0, 0.5), (8, None, 0, 1.0),
                (16, None, 2, 1.0), (20, None, 0, 1.0), (20, 12, 0, 1.0), (32, None, 4, 1.0),
                (64, None, 0, 2.0), (64, 48, 8, 2.0), (128, None, 0, 4.0), (128, 96, 0, 4.0)):
            self.clear_locks()
            eff = min(cpus if quota is None else quota, cpus - outside)
            self.cpus, self.cost = cpus, (cost, 410)
            for cf, sf, rf, wf in (
                    (0.0, 0.05, 0.20, 0.70), (0.30, 0.0, 0.20, 0.40), (0.30, 0.0, 0.20, 0.45), (0.45, 0.05, 0.10, 0.35),
                    (0.55, 0.05, 0.05, 0.25), (0.55, 0.05, 0.05, 0.30), (0.55, 0.05, 0.20, 0.20), (0.55, 0.05, 0.25, 0.20),
                    (0.60, 0.0, 0.0, 0.35), (0.70, 0.0, 0.05, 0.15), (0.70, 0.0, 0.05, 0.20), (0.75, 0.0, 0.05, 0.10),
                    (0.75, 0.0, 0.05, 0.15), (0.80, 0.05, 0.05, 0.10)):
                check, seats, run, wait = (round(eff * f, 4) for f in (cf, sf, rf, wf))
                snap = {"cpus": cpus, "free_mb": 131072, "mem_total_mb": 131072, "slice_cpu_used": check, "kept_cpu": check,
                        "outside_cpu_used": outside, "building_cpu_used": run, "building_cpu_waited": wait,
                        "seats_cpu_used": seats, **({} if quota is None else {"slice_cpu_quota": quota})}
                for held_n in (0, 1, max(1, int(check / cost))):
                    want = expected_no_head(eff, check=check, seats=seats, run=run, wait=wait, cost=cost, held=held_n)
                    with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(snap)}), \
                            patch.object(host, "kept_cpu", return_value=check), \
                            (self.others(held_n, self.cost) if held_n else ExitStack()):
                        self.assertEqual(self.slots(since=900.0), want, (cpus, quota, outside, cost, held_n, check, seats, run, wait))
                    checked += 1
        self.assertGreaterEqual(checked, 500)
        # Missing/invalid readings and invalid landing_since still keep existing admission (9 on 20 cores).
        self.clear_locks()
        self.cpus, self.cost = 20, COST
        base = {"cpus": 20, "free_mb": 65536, "mem_total_mb": 65536, "slice_cpu_used": 11, "kept_cpu": 11,
                "outside_cpu_used": 0, "building_cpu_used": 1, "building_cpu_waited": 6, "seats_cpu_used": 1}
        for bad in ({"kept_cpu": None}, {"kept_cpu": ...}, {"kept_cpu": -1}, {"kept_cpu": True}, {"seats_cpu_used": None},
                    {"seats_cpu_used": -1}, {"outside_cpu_used": None}, {"building_cpu_used": None}, {"building_cpu_used": -1},
                    {"building_cpu_waited": None}, {"building_cpu_waited": 0}, {"slice_cpu_quota": "bad"}):
            snap = {k: v for k, v in (base | bad).items() if v is not ...}
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(snap)}), patch.object(host, "kept_cpu", return_value=11.0):
                self.assertEqual(self.slots(since=900.0), 9, bad)
        with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(base)}), patch.object(host, "kept_cpu", return_value=11.0):
            self.assertEqual([self.slots(since=s) for s in (None, 0, -5, True, "900", float("nan"), 1600)], [9] * 7)


if __name__ == "__main__":
    unittest.main()
