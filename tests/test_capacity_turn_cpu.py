"""A model turn uses an eligible helper when this worker's CPU affinity or enclosing cgroup
`cpu.max` quota leaves less than the turn's CPU allowance, and stays home once both host
headroom and the caller's hard CPU ceiling fit.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import config, host, machine_turn  # noqa: E402
from fixtures import akconfig, akmachine, fakeadapter, taskfile  # noqa: E402
from fixtures.akbin import Home  # noqa: E402
from fixtures.fakegh import GitHub  # noqa: E402
from fixtures.gitrig import Rig  # noqa: E402

WHERE = 'echo "${container:-here}" >"${AK_HAND_IN%/*}/where"'


def readings_json(cpus=16, load=0, free_mb=16000, *, limit=None, include_limit=True):
    data = {"cpus": cpus, "load": load, "free_mb": free_mb, "mem_total_mb": 32000}
    if include_limit:
        data["caller_cpu_limit"] = limit
    return json.dumps(data)


class TurnCpuPlacement(unittest.TestCase):
    def setup_home(self, extra='[machines.acme-linux]\nwork = ["turns"]\n', cpus=2):
        home = Home()
        self.addCleanup(home.close)
        rig = Rig(home, "widgets", files={
            "AGENTS.md": "---\nhealth: none\ntests: true\n---\n# widgets\n",
            "tools/helper/Containerfile": "FROM acme\n"})
        GitHub(home).grant(rig.slug, "WRITE")
        akconfig.write(home, ["opus", "astra"], extra=extra)
        fakeadapter.install(home, claude={"sh": f"{WHERE}; echo x >x.txt",
                                          "final": "## Summary\nedited", "hand_in": [["done"]]},
                            codex={"sh": WHERE, "final": "Handed in.", "hand_in": [["done"]]})
        machine = akmachine.install(home, cpus=cpus)
        for harness, version in (("claude", "1.2.3"), ("codex", "4.5.6")):
            home.fake(harness, f"#!/bin/sh\necho {version}\n")
            place = machine / "home/.agentkit-helper/harness" / harness / version
            place.mkdir(parents=True)
            (place / harness).touch(0o755)
        return home, rig, machine

    def where(self, home, rig, title, readings, *, extra_env=None):
        runs = home.path / ".agentkit/runs"
        before = {p for p in runs.iterdir() if p.is_dir()} if runs.exists() else set()
        task = taskfile.write(home, rig.path, title, done_when=("test -f x.txt",))
        done = home.ak("run", str(task), "--no-merge",
                       env={"AK_HOST_READINGS": readings, **(extra_env or {})}, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        added = sorted({p for p in runs.iterdir() if p.is_dir()} - before)
        self.assertEqual(len(added), 1, added)
        return [path.read_text().strip() for path in sorted(added[0].rglob("where"))]

    def test_tight_ceiling_equality_and_injected_isolation(self):
        home, rig, _ = self.setup_home()
        # Tight caller limits (1-CPU affinity, 0.5 child quota, 1.5 parent quota) offload.
        for label, limit in (("One CPU", 1), ("Half CPU", 0.5), ("Parent 1.5", 1.5)):
            self.assertEqual(self.where(home, rig, label, readings_json(limit=limit)),
                             ["docker"] * 2)
        # Equality fits even with host load > 0; load is never subtracted from caller ceiling.
        self.assertEqual(self.where(home, rig, "Exact equality", readings_json(load=6, limit=2)),
                         ["here"] * 2)
        # Injected snapshot without caller_cpu_limit ignores real cgroup files.
        cgroups, membership = home.root / "tight-cg", home.root / "cgroup"
        (cgroups / "worker.scope").mkdir(parents=True)
        (cgroups / "worker.scope/cpu.max").write_text("50000 100000\n")
        membership.write_text("0::/worker.scope\n")
        self.assertEqual(
            self.where(home, rig, "Injected isolated", readings_json(include_limit=False),
                       extra_env={"AK_CGROUP_ROOT": str(cgroups),
                                  "AK_CGROUP_FILE": str(membership)}),
            ["here"] * 2)

    def test_fallback_when_no_eligible_helper_can_take_the_turn(self):
        extra = ('[machines.acme-tests]\nwork = ["tests"]\n'
                 '[machines.acme-linux]\nwork = ["turns"]\n')
        home, rig, machine = self.setup_home(extra=extra)
        battery = machine / "home/power_supply/BAT0"
        battery.mkdir(parents=True)
        (battery / "type").write_text("Battery\n")
        (battery / "status").write_text("Discharging\n")
        self.assertEqual(self.where(home, rig, "No eligible helper", readings_json(limit=1)),
                         ["here"] * 2)


class TurnCpuRoomHere(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-turn-cpu-", dir=REPO)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(config, "HOME", self.root / "home"))
        config.HOME.mkdir()
        self.proc = self.root / "proc"
        self.proc.mkdir()
        stack.enter_context(patch.object(host, "PROC", self.proc))
        self.cgroups = self.root / "cgroups"
        self.parent = self.cgroups / "acme.slice"
        self.worker = self.parent / "worker.scope"
        self.worker.mkdir(parents=True)
        self.membership = self.root / "cgroup"
        self.membership.write_text("0::/acme.slice/worker.scope\n")
        env = {k: v for k, v in os.environ.items()
               if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD")}
        env.update(AK_CGROUP_ROOT=str(self.cgroups), AK_CGROUP_FILE=str(self.membership))
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        self.set_host()

    def set_host(self, free_mb=16000, total_mb=32000, load=0.0):
        (self.proc / "meminfo").write_text(
            f"MemTotal: {total_mb * 1024} kB\nMemAvailable: {free_mb * 1024} kB\n")
        (self.proc / "loadavg").write_text(f"{load:.2f} 0.00 0.00 1/100 1\n")

    def set_quota(self, directory, text):
        path = directory / "cpu.max"
        path.unlink(missing_ok=True) if text is None else path.write_text(text)

    def test_changing_inherited_quotas_affinity_equality_and_no_sleep_or_fork(self):
        with patch.object(host, "cpu_count", return_value=16), \
                patch.object(os, "sched_getaffinity", return_value=set(range(16))), \
                patch.object(time, "sleep", side_effect=AssertionError("must not sleep")), \
                patch.object(subprocess, "run", side_effect=AssertionError("must not fork")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("must not fork")):
            # Child 0.5 fails; lifting exposes parent 1.5; root 1.0 beats parent 3.0.
            self.set_quota(self.worker, "50000 100000\n")
            self.set_quota(self.parent, "300000 100000\n")
            with patch.object(host, "host_readings", wraps=host.host_readings) as spy:
                self.assertFalse(machine_turn._room_here())
                self.assertEqual(spy.call_count, 1)
            self.set_quota(self.worker, "max 100000\n")
            self.set_quota(self.parent, "150000 100000\n")
            self.assertFalse(machine_turn._room_here())
            self.set_quota(self.parent, "300000 100000\n")
            self.set_quota(self.cgroups, "100000 100000\n")
            self.assertFalse(machine_turn._room_here())
            # Root equality (2.0) fits even with host load = 6.0; just below fails; lifting recovers.
            self.set_host(load=6.0)
            self.set_quota(self.cgroups, "200000 100000\n")
            self.assertTrue(machine_turn._room_here())
            self.set_quota(self.cgroups, "199999 100000\n")
            self.assertFalse(machine_turn._room_here())
            self.set_quota(self.cgroups, "max 100000\n")
            self.assertTrue(machine_turn._room_here())

        # Changing affinity refreshes each placement; real sched_setaffinity works end-to-end.
        self.set_host(load=0.0)
        with patch.object(host, "cpu_count", return_value=16):
            with patch.object(os, "sched_getaffinity", return_value={0}):
                self.assertFalse(machine_turn._room_here())
            with patch.object(os, "sched_getaffinity", return_value={0, 1}):
                self.assertTrue(machine_turn._room_here())
            if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
                orig = os.sched_getaffinity(0)
                if len(orig) >= 2:
                    try:
                        os.sched_setaffinity(0, {min(orig)})
                        self.assertFalse(machine_turn._room_here())
                    finally:
                        os.sched_setaffinity(0, orig)
                    self.assertTrue(machine_turn._room_here())

    def test_small_and_large_hosts_require_both_checks(self):
        cases = ((1, 0.0, {0, 1}, "400000 100000\n", False),
                 (2, 0.0, {0, 1}, "200000 100000\n", True),
                 (2, 0.5, {0, 1}, "200000 100000\n", False),
                 (2, 0.0, {0}, "400000 100000\n", False),
                 (32, 6.0, {0, 1}, "200000 100000\n", True),
                 (32, 30.5, set(range(32)), "800000 100000\n", False),
                 (32, 0.0, {0}, "max 100000\n", False))
        for cpus, load, affinity, quota, expected in cases:
            with self.subTest(cpus=cpus, load=load, affinity=len(affinity), quota=quota):
                self.set_host(load=load)
                self.set_quota(self.parent, quota)
                with patch.object(host, "cpu_count", return_value=cpus), \
                        patch.object(os, "sched_getaffinity", return_value=affinity):
                    self.assertIs(machine_turn._room_here(), expected)

    def test_absent_support_invalid_values_and_other_evidence_intact(self):
        self.set_quota(self.parent, "150000 100000\n")
        for bad_aff in (AttributeError("unsupported"), OSError("enosys"), lambda _p: set()):
            with self.subTest(bad_aff=bad_aff), patch.object(host, "cpu_count", return_value=8), \
                    patch.object(os, "sched_getaffinity", side_effect=bad_aff):
                self.assertEqual(host._caller_cpu_limit(), 1.5)
                self.assertFalse(machine_turn._room_here())
        for bad in ("", "bad", "0 100000\n", "-50000 100000\n", "50000 -100000\n",
                    "-50000 -100000\n", "100000 0\n", "50000 100000 extra\n",
                    f"{'9' * 400} 1\n", f"1 {'9' * 400}\n"):
            self.set_quota(self.worker, bad)
            with patch.object(os, "sched_getaffinity", return_value=set(range(8))):
                self.assertEqual(host._caller_cpu_limit(), 1.5)
        self.set_quota(self.worker, None)
        self.set_quota(self.cgroups, "50000 100000\n")
        for text in (None, "", "0::\n", "0::worker.scope\n", "0::/.\n",
                     "0::/../escape\n", "1:cpu:/acme.slice\n"):
            self.membership.unlink(missing_ok=True) if text is None else self.membership.write_text(text)
            with patch.object(host, "cpu_count", return_value=16), \
                    patch.object(os, "sched_getaffinity", return_value={0, 1, 2, 3}):
                self.assertEqual(host._caller_cpu_limit(), 4)
                self.assertTrue(machine_turn._room_here())
            with patch.object(os, "sched_getaffinity", side_effect=AttributeError):
                self.assertIsNone(host._caller_cpu_limit())
        self.membership.write_text("0::/\n")
        with patch.object(host, "cpu_count", return_value=16), \
                patch.object(os, "sched_getaffinity", return_value={0, 1, 2, 3}):
            self.assertEqual(host._caller_cpu_limit(), 0.5)
            self.assertFalse(machine_turn._room_here())
        base = {"cpus": 8, "load": 0, "free_mb": 16000, "mem_total_mb": 32000}
        for bad in (None, "1", True, False, 0, 0.0, -1, -0.5,
                    float("nan"), float("inf"), float("-inf")):
            with patch.object(host, "host_readings", return_value={**base, "caller_cpu_limit": bad}):
                self.assertTrue(machine_turn._room_here())
            with patch.object(host, "host_readings",
                              return_value={**base, "load": 6.5, "caller_cpu_limit": bad}):
                self.assertFalse(machine_turn._room_here())
        for mem in ({"free_mb": 10000}, {"unit_memory_max_headroom_mb": 512}):
            with patch.object(host, "host_readings",
                              return_value={**base, "caller_cpu_limit": 4, **mem}):
                self.assertFalse(machine_turn._room_here())

    def test_injected_isolation_and_no_extra_reads_on_default_host_readings(self):
        with patch.object(host, "_caller_cpu_limit", side_effect=AssertionError("must not read")), \
                patch.object(os, "sched_getaffinity", side_effect=AssertionError("must not read")):
            self.assertNotIn("caller_cpu_limit", host.host_readings())
            snap = {"cpus": 8, "load": 0, "free_mb": 16000, "mem_total_mb": 32000}
            self.assertEqual(host.host_readings(source=snap, caller_cpu_limit=True), snap)
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps(snap)}):
                self.assertTrue(machine_turn._room_here())
            with patch.dict(os.environ, {"AK_HOST_READINGS": json.dumps({**snap, "caller_cpu_limit": 1.5})}):
                self.assertFalse(machine_turn._room_here())


if __name__ == "__main__":
    unittest.main()
