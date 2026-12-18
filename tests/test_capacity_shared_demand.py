"""Landing-line checks share CPU with stalling runs by measured demand and wait age.
Offline: temporary HOME/RUNS/cgroups, fake /proc, injected clock, no archive scan or extra sample."""

from contextlib import ExitStack, contextmanager
import fcntl
import functools
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host, orch, record  # noqa: E402

SUITE, COST = "echo $AK_SHARD", (1.0, 410)
PSI_ROW = "avg10=0.00 avg60=0.00 avg300=0.00 total={}\n"


class SharedDemandAdmission(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".ak-test-shared-demand-", dir=REPO)))
        self.proc, self.cgroups, self.repo = (self.root / p for p in ("proc", "cgroups", "repo"))
        self.slice_dir, self.runs_dir = self.cgroups / "agentkit.slice", self.cgroups / "agentkit.slice/agentkit-runs.slice"
        self.worker_dir, self.run_scope = self.runs_dir / "lander.scope", self.runs_dir / "run1.scope"
        for p in (self.proc, self.repo, self.worker_dir, self.run_scope, *(self.root / n for n in ("home", "runs", "state"))):
            p.mkdir(parents=True, exist_ok=True)
        for p, t in ((self.worker_dir / "cpu.weight", f"{host.CPU_WEIGHT_MAX}\n"), (self.run_scope / "cpu.weight", "40\n"),
                     (self.proc / "loadavg", "0.00 0.00 0.00 1/100 1\n"),
                     (self.proc / "meminfo", "MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n"),
                     (self.root / "cgroup", "0::/agentkit.slice/agentkit-runs.slice/lander.scope\n")):
            p.write_text(t)
        env = {k: v for k, v in os.environ.items() if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD", "AK_MAX_RUNS")}
        self.enterContext(patch.dict(os.environ, env | {"HOME": str(self.root / "home"), "AK_CGROUP_ROOT": str(self.cgroups), "AK_CGROUP_FILE": str(self.root / "cgroup")}, clear=True))
        real_open = os.open
        def nonblocking(path, flags, *a, **kw):
            if isinstance(path, (str, bytes, os.PathLike)) and (p := Path(os.fsdecode(path))).is_relative_to(self.root) and p.is_fifo() and not flags & os.O_NONBLOCK:
                raise AssertionError(f"FIFO opened blocking: {p}")
            return real_open(path, flags, *a, **kw)
        for name in ("builtins.open", "io.open"):
            self.enterContext(patch(name, functools.partial(open, opener=nonblocking)))
        self.cpus, self.affinity, self.cost, self.now, self.samples, self.clock = 20, set(range(64)), COST, 1000.0, 0, 100.0
        for obj, attr, val in (
                (os, "open", nonblocking), *((config, n, self.root / n.lower()) for n in ("HOME", "RUNS", "STATE")),
                (host, "PROC", self.proc), (host, "cpu_count", lambda: self.cpus), (os, "sched_getaffinity", lambda _p=0: self.affinity),
                (orch, "slice_cgroup", lambda: self.slice_dir), (orch, "run_slice_cgroup", lambda: self.runs_dir),
                (gate, "suite_cost", lambda *_: (None, *self.cost)), (gate.time, "time", lambda: self.now),
                (host.time, "monotonic", lambda: self.clock), (host.time, "sleep", self._advance),
                *((record, fn, lambda *_a, **_k: self.fail("archive scan")) for fn in ("runs_now", "runs", "run_dirs"))):
            self.enterContext(patch.object(obj, attr, val))
        self.set_rates()

    def _advance(self, delay=0.0):
        self.samples, self.clock = self.samples + bool(delay), self.clock + delay
        for path, rate in self.rates.items():
            self.totals[path] += rate * delay * 1e6
            (path if path.name == "cpu.pressure" else path / "cpu.stat").write_text(
                f"some {PSI_ROW.format(0)}full {PSI_ROW.format(round(self.totals[path]))}"
                if path.name == "cpu.pressure" else f"usage_usec {round(self.totals[path])}\n")

    def set_rates(self, *, check=0.0, run=6.0, wait=4.0, seats=0.0, outside=0.0, ak=None):
        runs, ak_rate = check + run, (check + run + seats) if ak is None else ak
        self.rates = {self.cgroups: ak_rate + outside, self.slice_dir: ak_rate, self.runs_dir: runs,
                      self.worker_dir: check, self.run_scope: run, self.run_scope / "cpu.pressure": wait}
        self.totals = dict.fromkeys(self.rates, 0.0)
        self._advance(0.0)

    def write_waiter(self, *, queued_at=900.0, at=None, since=995.0, queue=None, running=1, drop=(), **extra):
        if (d := config.RUNS / "r1").is_symlink():
            d.unlink()
        d.mkdir(exist_ok=True)
        run = {k: v for k, v in {"run_id": "r1", "state": "queued", "slot_waiting": True, "run_depth": 0, "queued_at": queued_at, **extra}.items() if k not in drop}
        for p, data in ((config.RUNS / ".slots.queue", {"at": self.now if at is None else at, "running": running, "since": since, "queue": ["r1"] if queue is None else queue}),
                        (d / "run.json", run)):
            p.unlink(missing_ok=True)
            p.write_text(json.dumps(data))

    @contextmanager
    def hold(self, command=SUITE, *, landing=True, since=900.0, run_dir=None):
        ctx = None if run_dir else {"repo": str(self.repo), "run_id": "lander", "landing": landing, **({} if since is None else {"since": since})}
        held = gate._acquire_gate_turn(run_dir, self.root / "gate.log", None, command, self.repo, context=ctx, wait=False)
        try:
            yield held
        finally:
            held and held.release()

    def slots(self, command=SUITE, **kw):
        with self.hold(command, **kw) as held:
            return len(held.slots) if held else 0

    @contextmanager
    def others(self, count, cost=COST):
        with ExitStack() as stack:
            with gate._place_costs():
                start = gate._heavy_max_existing() + 1
                for i in range(start, start + count):
                    fh = stack.enter_context(gate.gate_lock(self.repo, i).open("a"))
                    fcntl.flock(fh, fcntl.LOCK_EX)
                    gate._say_cost(fh, cost)
            yield

    def test_simulated_cgroup_demand_sharing_lending_and_reconsideration(self):
        cases = (  # 21 simulated cgroup cases: wait-age split, lending, seats, outside, quotas, one/many cores
            ("equal-20", 9, dict(run=6, wait=4)), ("older-check-20", 14, dict(since=700, q_at=980, run=6, wait=4)),
            ("older-run-20", 4, dict(since=980, q_at=700, run=10, wait=5)), ("ratio-2-to-1", 12, dict(since=800, run=6, wait=4)),
            ("zero-ages-equal", 9, dict(since=1000, q_at=1000, run=6, wait=4)), ("lend-unused", 14, dict(run=2, wait=1, seats=1)),
            ("seats-eat-lend", 11, dict(run=2, wait=1, seats=4)), ("seats-clamped-zero", 15, dict(run=2, wait=1, ak=1)),
            ("slice-quota-10", 4, dict(run=5, wait=3, cmax="1000000 100000\n")), ("outside-4", 7, dict(run=6, wait=4, outside=4)),
            ("cpuset-10", 7, dict(since=700, q_at=980, run=4, wait=2, cset="0-9\n")), ("uncontested-no-stall", 20, dict(run=8, wait=0)),
            ("run-zero-stalling", 9, dict(run=0, wait=9)), ("already-using-5", 4, dict(check=5, run=6, wait=4)),
            ("already-at-target", 1, dict(check=9, run=6, wait=4)), ("check-using-with-lend", 10, dict(check=4, run=2, wait=1, seats=1)),
            ("one-core-min-progress", 1, dict(cpus=1, cost=(0.5, 410), run=0.4, wait=0.3)),
            ("one-core-older-check", 1, dict(cpus=1, cost=(0.5, 410), since=700, q_at=980, run=0.2, wait=0.2)),
            ("many-cores-equal", 28, dict(cpus=64, run=20, wait=15)), ("many-cores-older-check", 44, dict(cpus=64, since=700, q_at=980, run=20, wait=15)),
            ("many-cores-older-run", 12, dict(cpus=64, since=980, q_at=700, run=30, wait=20)))
        for label, want, spec in cases:
            with self.subTest(label):
                o = dict(spec)
                self.cpus, self.cost, self.samples = o.pop("cpus", 20), o.pop("cost", COST), 0
                self.write_waiter(queued_at=o.pop("q_at", 900))
                for fname, key in (("cpu.max", "cmax"), ("cpuset.cpus.effective", "cset")):
                    (self.runs_dir / fname).unlink(missing_ok=True) if (t := o.pop(key, None)) is None else (self.runs_dir / fname).write_text(t)
                since = o.pop("since", 900)
                self.set_rates(**o)
                self.assertEqual((self.slots(since=since), self.samples), (want, 1))
        self.cpus, self.cost = 20, COST
        self.write_waiter()
        for held_n, check_u, since, want in ((16, 5.0, 900.0, 4), (18, 10.4, 700.0, 2)):
            self.set_rates(check=check_u)
            with self.others(held_n):
                self.assertEqual(self.slots(since=since), want)
        self.set_rates()
        with self.hold(since=900.0) as held:
            self.set_rates(check=9.0)
            first = (len(held.slots), held.more(held.slots, 0, COST)[0], self.slots(since=900.0))
            self.set_rates(check=5.0)
            held.slots += (added := held.more(held.slots, 0, COST)[0])
            self.write_waiter(state="running", slot_waiting=False)
            self.set_rates(check=9.0)
            self.assertEqual((*first, len(added), len(held.more(held.slots, 0, COST)[0])), (9, [], 0, 4, 7))
        self.cpus, self.cost = 1, (0.5, 410)
        self.write_waiter()
        self.set_rates(run=0.4, wait=0.3)
        with self.hold(since=900.0) as held:
            one_core = (len(held.slots), self.slots(since=900.0))
        self.cpus, self.cost = 20, COST
        self.set_rates()
        (lrun := config.RUNS / "landrun").mkdir()
        (lrun / "run.json").write_text(json.dumps({"run_id": "landrun", "repo": str(self.repo), "landing": True}))
        (lrun / "landing_since").write_text("900.0")
        with patch.object(gate, "_gate_waiter_before", return_value=False):
            ordinary = (gate.places(*COST), gate.fits_whole(SUITE, self.repo), gate.derived_heavy_limit(running=0, job_cpus=1.0),
                        gate.whole_checks_that_fit(), "heavy suites: 20" in gate.host_status_line(),
                        self.slots(landing=False), self.slots(run_dir=lrun))
        self.affinity = {0, 1, 2}
        aff, self.affinity = self.slots(since=700.0), set(range(64))
        (self.proc / "meminfo").write_text("MemTotal: 10240000 kB\nMemAvailable: 3307520 kB\n")
        mem = self.slots(since=700.0)
        (config.HOME / config.CONFIG_NAME).write_text("max_gates = 2\n")
        with self.others(1):
            self.assertEqual((one_core, ordinary, aff, mem, self.slots("true", since=900.0)),
                             ((1, 0), (20, False, 14, 20, True, 20, 20), 3, 3, 1))

    def test_snapshots_kept_injection_and_invalid_queue_or_signals(self):
        snap = {"cpus": 20, "free_mb": 65536, "mem_total_mb": 65536, "slice_cpu_used": 6, "kept_cpu": 0,
                "outside_cpu_used": 0, "building_cpu_used": 6, "building_cpu_waited": 4, "seats_cpu_used": 0}
        for patch_s, kept, since, q_at, want in (
                ({}, 0.0, 900, 900, 9), ({}, 0.0, 700, 980, 14), ({"building_cpu_used": 10, "building_cpu_waited": 5}, 0.0, 980, 700, 4),
                ({"kept_cpu": 5}, 5.0, 900, 900, 4), ({"outside_cpu_used": 4}, 0.0, 900, 900, 7), ({"slice_cpu_quota": 10}, 0.0, 900, 900, 4),
                ({"cpus": 4, "building_cpu_used": 2, "building_cpu_waited": 1}, 0.0, 900, 900, 1), ({"cpus": 4, "building_cpu_used": 0.4, "building_cpu_waited": 0.2}, 0.0, 900, 900, 3),
                ({"cpus": 64, "building_cpu_used": 20, "building_cpu_waited": 15}, 0.0, 900, 900, 28), ({"cpus": 64, "building_cpu_used": 4, "building_cpu_waited": 2, "seats_cpu_used": 2}, 0.0, 900, 900, 49),
                *((p, 0.0, 900, 900, 20) for p in ({"kept_cpu": None}, {"kept_cpu": ...}, {"seats_cpu_used": -1},
                    {"seats_cpu_used": None}, {"outside_cpu_used": None}, {"slice_cpu_quota": "bad"}, {"building_cpu_waited": 0}))):
            self.write_waiter(queued_at=q_at)
            raw = {k: v for k, v in (snap | patch_s).items() if v is not ...}
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(raw)}), patch.object(host, "kept_cpu", return_value=kept):
                self.assertEqual(self.slots(since=since), want)
        self.assertEqual([self.slots(since=s) for s in (None, 0, -5, True, "900", float("nan"), 1600)], [20] * 7)
        (target := self.root / "outside.json").write_text(json.dumps({"run_id": "r1", "state": "queued", "slot_waiting": True, "queued_at": 900}))
        old, q, rj, pid, me = self.now - 4.5 * gate.SLOT_POLL, config.RUNS / ".slots.queue", config.RUNS / "r1/run.json", 4242, {"boot": "b1", "ticks": 7}
        long_name = "r" * (os.pathconf(config.RUNS, "PC_NAME_MAX") + 1)
        bad = ({"at": 800}, {"at": 1600}, {"at": 996, "queued_at": 999}, {"queued_at": 1600}, {"at": 999, "since": 1000}, {"queue": ["../escape"]},
               {"queue": [long_name]}, {"queue": ["r1", long_name]}, {"at": old, "since": old - 1, "queued_at": old - 2, "queue": ["r1", long_name]},
               {"queue": ["r1", "r1"]}, {"at": old, "since": old - 1, "queued_at": 500, "queue": ["r1", None]}, {"running": -1},
               {"run_id": "other"}, {"state": "running"}, {"state": "passed"}, {"slot_waiting": False}, {"run_depth": 1}, {"run_depth": True},
               {"run_depth": 0.0}, {"queued_at": None}, {"queued_at": 0}, {"queued_at": True}, {"queued_at": "900"}, {"pid": None}, {"pid": 0},
               {"pid": -1}, {"pid": True}, {"pid": "123"}, {"pid": 2**31}, {"pid": 2**40}, {"process_identity": me}, {"pid": pid, "process_identity": "bad"},
               {"pid": pid, "process_identity": {}}, {"pid": pid, "process_identity": {**me, "boot": "other"}}, {"pid": pid, "process_identity": {**me, "ticks": 8}},
               {"pid": 99999, "process_identity": me})
        alive = True
        with patch.object(host, "process_identity", side_effect=lambda p: me if alive and p == pid else None):
            for setup in (lambda: q.unlink(missing_ok=True), *(lambda kw=kw: self.write_waiter(**kw) for kw in bad),
                          lambda: (self.write_waiter(), q.write_text(q.read_text().replace('"queue":', '"queue": [], "queue":'))),
                          lambda: (self.write_waiter(), rj.write_text(rj.read_text().replace('"state":', '"state": "stopped", "state":'))),
                          *(lambda t=t: q.write_text(t) for t in ("{", '{"at": Infinity, "running": 1, "queue": ["r1"], "since": 900}', '{"at": 1000, "running": 1, "queue": "r1", "since": 900}')),
                          *(lambda p=p, k=k: (self.write_waiter(), p.unlink(), p.symlink_to(target) if k == "s" else os.mkfifo(p)) for p in (rj, q) for k in ("s", "f")),
                          lambda: (self.write_waiter(), shutil.rmtree(config.RUNS / "r1"), (config.RUNS / "r1").symlink_to(self.root, target_is_directory=True))):
                self.assertEqual((setup(), self.slots())[1], 20)
            orig, rw = config.read_regular, lambda p, d: ((t := p.with_suffix(".tmp")).write_text(json.dumps(json.loads(p.read_text()) | d)), t.replace(p))
            head_muts = (*(lambda d=d: rw(rj, d) for d in ({"state": "running", "slot_waiting": False}, {"state": "passed"},
                         {"queued_at": 950.0}, {"run_id": "other"}, {"slot_waiting": 1})), rj.unlink, lambda: rj.write_text("{"),
                         lambda: (rj.unlink(), rj.symlink_to(target)), lambda: (rj.unlink(), os.mkfifo(rj)))
            exp = self.now - 4 * gate.SLOT_POLL
            def drop_owner():
                nonlocal alive
                alive = False
            races = (
                *((q, 1, lambda nq=nq: rw(q, {"queue": nq}), {}) for nq in ([], ["r2"])),
                *((when, n, act, {}) for when, n in ((rj, 1), (q, 2)) for act in head_muts),
                (q, 2, lambda: rw(q, {"queue": [], "running": 2}), {}),
                (rj, 2, lambda: rw(q, {"queue": [], "running": 2}), {}),
                (q, 2, lambda: setattr(self, "now", self.now + 0.25), {"at": exp + 0.125, "since": exp, "queued_at": exp}),
                (q, 2, drop_owner, {"pid": pid, "process_identity": me}),
            )
            for when, n, act, wkw in races:
                self.now, alive = 1000.0, True
                self.write_waiter(**wkw)
                seen = 0
                def mutate(path, *a, when=when, n=n, act=act):
                    nonlocal seen
                    data = orig(path, *a)
                    if path == when and (seen := seen + 1) == n:
                        act()
                    return data
                with patch.object(config, "read_regular", side_effect=mutate):
                    self.assertEqual((self.slots(), seen >= n), (20, True))
            self.now, alive = 1000.0, True
            self.assertEqual([self.write_waiter(**ok) or self.slots() for ok in (
                {"drop": ("run_depth",)}, {"run_depth": None}, {"pid": 12345}, {"pid": pid, "process_identity": me})], [9, 9, 9, 9])
        (self.worker_dir / "cpu.weight").write_text("40\n")
        self.assertEqual(self.slots(), 14)


if __name__ == "__main__":
    unittest.main()
