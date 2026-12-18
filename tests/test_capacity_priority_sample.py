"""One real priority window measures CPU kept by runs and used elsewhere in their slice.
Offline: a temporary cgroup tree whose counters advance during the one patched sleep."""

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
from agentkit import config, gate, host  # noqa: E402

MAX = host.CPU_WEIGHT_MAX
ROW = "avg10=0.00 avg60=0.00 avg300=0.00 total={0}\n"


class PrioritySample(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-priority-", dir=REPO)))
        self.cg, self.proc, self.membership = (self.root / n for n in ("cg", "proc", "cgroup"))
        self.slice = self.cg / "ak.slice"
        (self.proc / "pressure").mkdir(parents=True)
        (self.proc / "meminfo").write_text("MemTotal: 67108864 kB\nMemAvailable: 67108864 kB\n")
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root)}, clear=True))
        for target, name, value in (
                (host, "PROC", self.proc), (host, "cpu_count", lambda: 20),
                (config, "HOME", self.root), (host.time, "monotonic", lambda: self.clock)):
            self.enterContext(patch.object(target, name, value))
        self.tree()

    def tree(self, runs="runs.slice"):
        shutil.rmtree(self.cg, ignore_errors=True)
        self.runs = self.slice / runs
        self.check, self.peer, self.run = (self.runs / f"{n}.scope" for n in ("check", "acme", "fix"))
        self.weigh(self.check, MAX)
        self.weigh(self.peer, MAX)
        self.weigh(self.run, 40)
        self.join(self.check)
        self.stalls = self.run / "cpu.pressure"
        self.rates = {self.cg: 10, self.slice: 8, self.runs: 6, self.run: 2,
                      self.stalls: 1, self.proc / "pressure/cpu": 0.05}

    def weigh(self, group, weight):
        group.mkdir(parents=True, exist_ok=True)
        (group / "cpu.weight").write_text(f"{weight}\n")

    def join(self, scope):
        self.membership.write_text(f"0::/{scope.relative_to(self.cg)}\n")

    def write(self):
        for path, cores in self.rates.items():
            total = 1000000 + round(cores * self.clock * 1000000)
            if path.name in ("cpu", "cpu.pressure"):
                path.write_text(f"some {ROW}full {ROW}".format(total))
            else:
                (path / "cpu.stat").write_text(f"usage_usec {total}\n")

    def sample(self, during=None, **kw):
        self.clock = 0
        self.write()

        def advance(delay):
            self.clock += delay
            self.write()
            if during:
                during()
        with patch.object(host.time, "sleep", side_effect=advance) as sleep:
            readings = host.host_readings(**{
                "cgroup_file": self.membership, "cgroup_root": self.cg, "slice_dir": self.slice,
                "cpu_dir": self.runs, "priority": True, **kw})
        sleep.assert_called_once_with(kw.get("pressure_window") or 0.1)
        return readings

    def facts(self, **kw):
        readings = self.sample(**kw)
        return readings["kept_cpu"], readings["seats_cpu_used"]

    def older(self, readings):
        return tuple(readings[key] for key in ("slice_cpu_used", "outside_cpu_used",
                                               "building_cpu_used", "building_cpu_waited"))

    def test_one_window_with_or_without_pressure(self):
        for runs, weight, window in (("runs.slice", 40, None), ("mid.slice/runs.slice", 0, 0.25)):
            self.tree(runs)
            self.weigh(self.run, weight)
            (self.runs / "cpu.max").write_text("700000 100000\n")
            with patch.object(host, "_cpu_weight", wraps=host._cpu_weight) as read:
                readings = self.sample(pressure_window=window)
            for scope in (self.check, self.peer, self.run):
                self.assertEqual([call.args[0] for call in read.call_args_list].count(scope), 2)
            # Runs keep 6 less the builder's 2. Other sessions used 8 less all 6.
            self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (4, 2))
            self.assertEqual(self.older(readings), (4, 2, 2, 1))
            self.assertEqual(readings["slice_cpu_quota"], 7)
            self.assertEqual(readings.get("cpu_pressure"), window and 5)
        ordinary = self.sample(priority=False)
        self.assertEqual(self.older(ordinary), (6, 2, 2, 1))
        self.assertFalse({"kept_cpu", "seats_cpu_used"} & ordinary.keys())
        self.weigh(self.run, MAX)
        self.rates[self.slice] = 5
        self.assertEqual(self.facts(), (6, 0))

    def test_only_direct_top_weight_callers_and_known_weights(self):
        for weight in ("bad", -1, MAX + 1):
            self.weigh(self.run, weight)
            self.assertEqual(self.facts(), (None, None))
        (self.run / "cpu.weight").unlink()
        self.assertEqual(self.facts(), (None, None))
        self.weigh(self.run, MAX)
        self.weigh(self.check, 40)
        self.assertEqual(self.facts(), (None, None))
        for parent in (self.check, self.slice / "seats.slice"):
            self.weigh(parent, MAX)
            self.weigh(parent / "nested.scope", MAX)
            self.join(parent / "nested.scope")
            self.assertEqual(self.facts(), (None, None))

    def test_membership_weights_and_identity_must_hold(self):
        def replace(path):
            old = path.rename(self.root / "old")
            shutil.copytree(old, path)
            shutil.rmtree(old)
        for case, change in (
                ("move", lambda: self.join(self.peer)),
                ("lose priority", lambda: self.weigh(self.check, 10)),
                ("change weight", lambda: self.weigh(self.run, 50)),
                ("new peer", lambda: self.weigh(self.runs / "new", MAX)),
                ("lost peer", lambda: shutil.rmtree(self.peer)),
                ("replace builder", lambda: replace(self.run)),
                ("replace caller", lambda: replace(self.check)),
                ("replace peer", lambda: replace(self.peer)),
                ("replace runs", lambda: replace(self.runs))):
            with self.subTest(case):
                self.tree()
                self.assertEqual(self.facts(during=change), (None, None))

    def test_stable_root_alias_and_retargeted_root(self):
        alias = self.root / "alias"
        alias.symlink_to(self.cg)
        parent = alias / self.slice.name
        paths = dict(cgroup_root=alias, slice_dir=parent, cpu_dir=parent / self.runs.name)
        self.assertEqual(self.facts(**paths), (4, 2))
        self.assertEqual(self.facts(cgroup_root=alias), (4, 2))

        def switch():
            # Even the inodes stay the same when the tree moves with the link.
            alias.unlink()
            alias.symlink_to(self.cg.rename(self.root / "other"))
        self.assertEqual(self.facts(during=switch, **paths), (None, None))

    def test_linked_scopes_are_not_direct_children(self):
        for path in (self.run, self.check):
            self.tree()
            path.symlink_to(path.rename(self.root / path.name))
            self.assertEqual(self.facts(), (None, None))

    def test_the_same_link_in_membership_and_runs_cannot_move_runs_out_of_the_slice(self):
        other = self.cg / "other.slice"
        other.mkdir()
        (other / "cpu.stat").write_text("usage_usec 0\n")
        self.assertEqual(self.facts(slice_dir=other), (None, None))
        moved = self.runs.rename(other / self.runs.name)
        self.runs.symlink_to(moved)
        self.assertEqual(self.facts(), (None, None))

        def restore():
            self.runs.unlink()
            moved.rename(self.runs)
        self.assertEqual(self.facts(during=restore), (None, None))

    def test_parent_after_link_is_its_physical_parent(self):
        other = self.cg / "other.slice"
        (other / "child").mkdir(parents=True)
        (other / "cpu.stat").write_text("usage_usec 0\n")
        link = self.slice / "child"
        link.symlink_to(other / "child")
        self.assertEqual(self.facts(slice_dir=link / ".."), (None, None))

    def test_each_builder_needs_a_stall_count_even_at_idle_weight(self):
        extra = self.runs / "extra.scope"
        self.weigh(extra, 0)
        self.rates[extra] = 1
        self.assertEqual(self.facts(), (None, None))
        self.rates[extra / "cpu.pressure"] = 0
        self.assertEqual(self.facts(), (3, 2))

    def test_every_count_must_be_steady(self):
        for path, body in ((self.cg / "cpu.stat", b"usage_usec 0\n"),
                           (self.slice / "cpu.stat", b"usage_usec 2000000\n" * 2),
                           (self.runs / "cpu.stat", b"\xff"),
                           (self.run / "cpu.stat", b"usage_usec 2e6\n"),
                           (self.stalls, b"full avg10=0.00 total=2000000\n"), (self.stalls, None)):
            with self.subTest(path=path, body=body):
                change = path.unlink if body is None else lambda: path.write_bytes(body)
                self.assertEqual(self.facts(during=change), (None, None))

    def test_reset_parent_still_binds_the_gate_to_16_of_20(self):
        self.rates.update({self.cg: 4, self.slice: 4, self.runs: 2})
        readings = self.sample(lambda: (self.slice / "cpu.stat").write_text("usage_usec 5\n"))
        self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (None, None))
        self.assertEqual(self.older(readings), (0, 4, 2, 1))
        self.assertEqual(gate.derived_heavy_limit(readings, 0, job_cpus=1, job_mem_mb=1), 16)

    def test_snapshots_keep_explicit_values_and_only_the_old_probe_runs(self):
        snapshot = {"slice_cpu_used": 6, "kept_cpu": 1, "seats_cpu_used": 3}
        os.environ["AK_HOST_READINGS"] = json.dumps(snapshot)
        with patch.object(Path, "read_text", side_effect=AssertionError("host read")), \
                patch.object(host.time, "sleep", side_effect=AssertionError("sample")):
            self.assertEqual(host.host_readings(source=snapshot, priority=True), snapshot)
            self.assertEqual(host.host_readings(cpu_dir=self.runs, priority=True), snapshot)
            with patch.dict(os.environ, {"AK_HOST_READINGS": "{}"}):
                self.assertEqual(host.host_readings(cpu_dir=self.runs, priority=True), {})
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        self.assertEqual(self.sample(), {**snapshot, "slice_cpu_used": 4})
        self.weigh(self.check, 100)
        with patch.object(host, "_cpu_weight", wraps=host._cpu_weight) as weight, \
                patch.object(Path, "iterdir", side_effect=AssertionError("listed siblings")):
            self.assertEqual(host.host_readings(cpu_dir=self.runs, priority=True), snapshot)
        weight.assert_called_once_with(self.check)


if __name__ == "__main__":
    unittest.main()
