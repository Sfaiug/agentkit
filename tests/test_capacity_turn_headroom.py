"""A model turn uses an eligible helper when an enclosing hard memory limit leaves this host
less than the turn's memory allowance, and stays home once that headroom meets the allowance.

Black-box placement runs on tests/fixtures/akmachine.py with simulated readings and power state;
direct `_room_here` checks also read real enclosing cgroup `memory.max` counters and reclaimable
file cache through `host.host_readings`.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agentkit import config, helper, host, machine_turn  # noqa: E402
from fixtures import akconfig, akmachine, fakeadapter, taskfile  # noqa: E402
from fixtures.akbin import Home  # noqa: E402
from fixtures.fakegh import GitHub  # noqa: E402
from fixtures.gitrig import Rig  # noqa: E402

MB = 1024 ** 2
ALLOWANCE_MB = helper.each_mb(machine_turn.MEMORY_MB, 0)
WHERE = 'echo "${container:-here}" >"${AK_HAND_IN%/*}/where"'


def readings_json(free_mb=16000, *, load=0, headroom=None, include_headroom=True):
    data = {"cpus": 4, "load": load, "free_mb": free_mb, "mem_total_mb": 32000}
    if include_headroom:
        data["unit_memory_max_headroom_mb"] = headroom
    return json.dumps(data)


class TurnHeadroomPlacement(unittest.TestCase):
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
        env = {"AK_HOST_READINGS": readings, **(extra_env or {})}
        done = home.ak("run", str(task), "--no-merge", env=env, timeout=300)
        self.assertEqual(done.code, 0, done.out + done.err)
        added = sorted({p for p in runs.iterdir() if p.is_dir()} - before)
        self.assertEqual(len(added), 1, added)
        return [path.read_text().strip() for path in sorted(added[0].rglob("where"))]

    def test_tight_parent_equality_and_recovery(self):
        home, rig, _ = self.setup_home()
        # Idle host (32000 total, 16000 available), tight parent at 512 MiB headroom.
        self.assertEqual(self.where(home, rig, "Tight parent", readings_json(headroom=512)),
                         ["docker"] * 2)
        # Exact equality with the turn allowance stays home without charging the 6400 MiB reserve.
        self.assertEqual(self.where(home, rig, "Exact equality",
                                    readings_json(headroom=ALLOWANCE_MB)), ["here"] * 2)
        # Zero headroom means exhausted; later recovery returns turns home.
        self.assertEqual(self.where(home, rig, "Exhausted parent", readings_json(headroom=0)),
                         ["docker"] * 2)
        self.assertEqual(self.where(home, rig, "Recovered parent",
                                    readings_json(headroom=ALLOWANCE_MB + 1024)), ["here"] * 2)

    def test_unknown_readings_low_physical_and_pinned_reserves(self):
        home, rig, _ = self.setup_home()
        # Unusable unit headroom leaves the physical decision alone.
        self.assertEqual(self.where(home, rig, "Unknown headroom",
                                    readings_json(headroom="unknown")), ["here"] * 2)
        # Low physical memory still sends turns away even with ample unit headroom.
        self.assertEqual(self.where(home, rig, "Low physical",
                                    readings_json(free_mb=10000, headroom=16000)), ["docker"] * 2)
        # Pinned zero reserve: physical check passes, tight unit headroom still offloads.
        self.assertEqual(self.where(home, rig, "Pinned zero reserve",
                                    readings_json(free_mb=5000, headroom=512),
                                    extra_env={"AK_MIN_FREE_MB": "0"}), ["docker"] * 2)
        # Pinned higher reserve: physical passes and unit equality is not charged the reserve.
        self.assertEqual(self.where(home, rig, "Pinned high reserve",
                                    readings_json(free_mb=17000, headroom=ALLOWANCE_MB),
                                    extra_env={"AK_MIN_FREE_MB": "12000"}), ["here"] * 2)

    def test_fallback_when_no_eligible_helper_can_take_the_turn(self):
        extra = ('[machines.acme-tests]\nwork = ["tests"]\n'
                 '[machines.acme-linux]\nwork = ["turns"]\n')
        home, rig, machine = self.setup_home(extra=extra)
        battery = machine / "home/power_supply/BAT0"
        battery.mkdir(parents=True)
        (battery / "type").write_text("Battery\n")
        (battery / "status").write_text("Discharging\n")
        self.assertEqual(self.where(home, rig, "No eligible helper", readings_json(headroom=512)),
                         ["here"] * 2)


class TurnHeadroomRoomHere(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=".ak-test-turn-headroom-", dir=REPO)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(config, "HOME", self.root / "home"))
        config.HOME.mkdir()
        self.proc = self.root / "proc"
        self.proc.mkdir()
        stack.enter_context(patch.object(host, "PROC", self.proc))
        stack.enter_context(patch.object(host, "cpu_count", return_value=4))
        self.cgroups = self.root / "cgroups"
        self.parent = self.cgroups / "acme.slice"
        self.worker = self.parent / "worker.scope"
        self.worker.mkdir(parents=True)
        membership = self.root / "cgroup"
        membership.write_text("0::/acme.slice/worker.scope\n")
        env = {k: v for k, v in os.environ.items()
               if k not in ("AK_HOST_READINGS", "AK_MIN_FREE_MB", "AK_MAX_LOAD")}
        env.update(AK_CGROUP_ROOT=str(self.cgroups), AK_CGROUP_FILE=str(membership))
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        self.set_host()

    def set_host(self, free_mb=16000, total_mb=32000, load=0.0):
        (self.proc / "meminfo").write_text(
            f"MemTotal: {total_mb * 1024} kB\nMemAvailable: {free_mb * 1024} kB\n")
        (self.proc / "loadavg").write_text(f"{load:.2f} 0.00 0.00 1/100 1\n")

    def set_cgroup(self, directory, *, cap_mb=None, current_mb=None, cache_mb=0):
        (directory / "memory.max").write_text("max" if cap_mb is None else str(cap_mb * MB))
        current = directory / "memory.current"
        if current_mb is None:
            current.unlink(missing_ok=True)
        else:
            current.write_text(str(current_mb * MB))
        (directory / "memory.stat").write_text(f"active_file 0\ninactive_file {cache_mb * MB}\n")

    def test_enclosing_hard_limit_reclaimable_cache_and_single_snapshot(self):
        self.set_cgroup(self.worker, cap_mb=None, current_mb=128)
        self.set_cgroup(self.parent, cap_mb=8192, current_mb=7680, cache_mb=0)
        with patch.object(host, "host_readings", wraps=host.host_readings) as spy:
            self.assertFalse(machine_turn._room_here())
            self.assertEqual(spy.call_count, 1)
        # Reclaimable cache restores exact equality with the turn allowance.
        self.set_cgroup(self.parent, cap_mb=8192, current_mb=7680, cache_mb=3584)
        self.assertTrue(machine_turn._room_here())
        # One MiB below the allowance does not fit.
        self.set_cgroup(self.parent, cap_mb=8192, current_mb=7680, cache_mb=3583)
        self.assertFalse(machine_turn._room_here())
        # Zero and negative headroom are exhausted; lowering usage recovers.
        for current_mb in (8192, 8400):
            self.set_cgroup(self.parent, cap_mb=8192, current_mb=current_mb, cache_mb=0)
            self.assertFalse(machine_turn._room_here())
        self.set_cgroup(self.parent, cap_mb=8192, current_mb=3072, cache_mb=0)
        self.assertTrue(machine_turn._room_here())
        # Unreadable or absent hard limit leaves the physical decision alone.
        self.set_cgroup(self.parent, cap_mb=8192, current_mb=None)
        self.assertTrue(machine_turn._room_here())
        self.set_host(free_mb=10000)
        self.assertFalse(machine_turn._room_here())

    def test_unusable_values_cpu_and_config_reserves(self):
        base = {"cpus": 4, "load": 0, "free_mb": 16000, "mem_total_mb": 32000}
        for bad in (None, "512", True, False, float("nan"), float("inf"), float("-inf")):
            with self.subTest(bad=bad):
                with patch.object(host, "host_readings",
                                  return_value={**base, "unit_memory_max_headroom_mb": bad}):
                    self.assertTrue(machine_turn._room_here())
                with patch.object(host, "host_readings",
                                  return_value={**base, "free_mb": 10000,
                                                "unit_memory_max_headroom_mb": bad}):
                    self.assertFalse(machine_turn._room_here())
        for low in (-512.5, -1, 0, 0.0, ALLOWANCE_MB - 0.5):
            with self.subTest(low=low), patch.object(
                    host, "host_readings",
                    return_value={**base, "unit_memory_max_headroom_mb": low}):
                self.assertFalse(machine_turn._room_here())
        # CPU check still holds even with ample unit headroom.
        with patch.object(host, "host_readings",
                          return_value={**base, "load": 2.5, "unit_memory_max_headroom_mb": 16000}):
            self.assertFalse(machine_turn._room_here())
        # Pinned reserves in config.toml apply to physical free memory, never to unit headroom.
        (config.HOME / config.CONFIG_NAME).write_text("min_free_mb = 12000\n")
        with patch.object(host, "host_readings",
                          return_value={**base, "free_mb": 16000,
                                        "unit_memory_max_headroom_mb": 16000}):
            self.assertFalse(machine_turn._room_here())
        with patch.object(host, "host_readings",
                          return_value={**base, "free_mb": 17000,
                                        "unit_memory_max_headroom_mb": ALLOWANCE_MB}):
            self.assertTrue(machine_turn._room_here())
        (config.HOME / config.CONFIG_NAME).write_text("min_free_mb = 0\n")
        with patch.object(host, "host_readings",
                          return_value={**base, "free_mb": 5000,
                                        "unit_memory_max_headroom_mb": ALLOWANCE_MB}):
            self.assertTrue(machine_turn._room_here())


if __name__ == "__main__":
    unittest.main()
