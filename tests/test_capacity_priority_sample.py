"""One priority window on a temporary cgroup tree advanced by the one patched sleep."""

from contextlib import contextmanager
import json
import os
from operator import itemgetter
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gate, host  # noqa: E402
from agentkit.run import RUN_CPU_WEIGHT  # noqa: E402

MAX = host.CPU_WEIGHT_MAX
ROW = "avg10=0.00 avg60=0.00 avg300=0.00 total={0}\n"


class PrioritySample(unittest.TestCase):
    older = itemgetter("slice_cpu_used", "outside_cpu_used", "building_cpu_used", "building_cpu_waited")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".ak-test-", dir=REPO)))
        (self.root / "pressure").mkdir()
        self.cg, self.membership = self.root / "cg", self.root / "cgroup"
        self.slice = self.cg / "ak.slice"
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.root)}, clear=True))
        for target, name, value in (
                (host, "PROC", self.root), (host, "cpu_count", lambda: 20),
                (config, "HOME", self.root), (host.time, "monotonic_ns", lambda: self.clock)):
            self.enterContext(patch.object(target, name, value))
        self.tree()

    def tree(self, runs="runs.slice"):
        shutil.rmtree(self.cg, ignore_errors=True)
        self.runs = self.slice / runs
        self.check, self.peer, self.run = (self.runs / f"{n}.scope" for n in ("check", "acme", "fix"))
        for path, weight in ((self.check, MAX), (self.peer, MAX), (self.run, RUN_CPU_WEIGHT)):
            self.weigh(path, weight)
        self.join(self.check)
        self.stalls = self.run / "cpu.pressure"
        self.rates = {self.cg: 10, self.slice: 8, self.runs: 6, self.run: 2,
                      self.stalls: 1, self.root / "pressure/cpu": 0.05}

    def weigh(self, group, weight):
        group.mkdir(parents=True, exist_ok=True)
        (group / "cpu.weight").write_text(f"{weight}\n")

    def join(self, scope):
        self.membership.write_text(f"0::/{scope.relative_to(self.cg)}\n")

    def advance(self, delay):
        self.clock = round(delay * 1_000_000_000)
        for path, cores in self.rates.items():
            total = 1000000 + round(cores * delay * 1000000)
            if path.name in ("cpu", "cpu.pressure"):
                path.write_text(f"some {ROW}full {ROW}".format(total))
            else:
                (path / "cpu.stat").write_text(f"usage_usec {total}\n")

    def sample(self, during=None, *, sampled=True, **kw):
        def advance(delay):
            self.advance(delay)
            if delay and during:
                during()
        advance(0)
        with patch.object(host.time, "sleep", side_effect=advance) as sleep:
            readings = host.host_readings(**{
                "cgroup_file": self.membership, "cgroup_root": self.cg, "slice_dir": self.slice,
                "cpu_dir": self.runs, "priority": True, **kw})
        if sampled:
            sleep.assert_called_once_with(kw.get("pressure_window") or 0.1)
        else:
            sleep.assert_not_called()
        return readings

    def facts(self, **kw):
        readings = self.sample(**kw)
        return readings["kept_cpu"], readings["seats_cpu_used"]

    def test_only_the_front_seat_can_take_a_sibling_seats_cpu(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        self.tree("agentkit-seats.slice")
        self.weigh(self.run, 100)
        self.weigh(self.peer, host.KERNEL_WEIGHT_MAX)
        self.advance(0)
        with patch.object(host.time, "sleep", self.advance):
            self.weigh(self.check, 100)
            self.assertIsNone(host.kept_cpu(self.slice))
            self.weigh(self.check, host.KERNEL_WEIGHT_MAX)
            self.assertEqual(host.kept_cpu(self.slice), 6)

    def test_idle_tests_beside_runs_do_not_count_as_seats(self):
        idle = self.slice / "chosen-acme"
        self.weigh(idle, 1)
        self.rates[idle] = 1
        self.assertEqual(self.facts(), (4, 2))
        self.clock = 0
        (idle / "cpu.idle").write_text("1\n")
        self.assertEqual(self.facts(), (4, 1))

    def test_promoted_chosen_cpu_counts_as_checks(self):
        chosen = self.slice / ("chosen-4151-" + "ab12" * 6)
        seat = self.slice / "seats.slice"
        for group in (chosen, seat):
            self.weigh(group, 1000)
            (group / "cpu.idle").write_text("0\n")
        self.rates.update({self.cg: 13, self.slice: 11, chosen: 4, seat: 1})
        alias = self.root / "alias"
        alias.symlink_to(self.cg)
        with patch.object(gate.time, "time", return_value=1000), \
                patch.object(gate, "_first_waiting_queued_at", return_value=900):
            for root, wait, free in ((self.cg, 8, 0.1), (alias, 8, 0.1),
                                     (Path(os.path.relpath(self.cg)), 8, 0.1), (self.cg, 1, 4.2)):
                self.rates[self.stalls] = wait
                readings = self.sample(cgroup_root=root)
                self.assertEqual(self.older(readings), (4, 2, 2, wait))
                self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (8, 1))
                self.assertAlmostEqual(gate._shared_cpu_free(readings, gate._effective_cpu(readings), 900), free)

        idle = self.slice / ("chosen-4152-" + "a" * 24)
        self.weigh(idle, 1)
        (idle / "cpu.idle").write_text("1\n")
        self.rates.update({self.cg: 15, self.slice: 13, idle: 2})
        self.assertEqual(self.facts(), (8, 1))

        def promote():
            (idle / "cpu.idle").write_text("0\n")
            self.weigh(idle, 1000)

        self.assertEqual(self.facts(during=promote), (None, None))
        self.assertEqual(self.facts(), (10, 1))
        self.rates.update({self.runs: 2.4, chosen: 0.6, idle: 0.2, self.slice: 4.2})
        self.assertEqual(self.facts(pressure_window=0.25), (1.2, 1))

    def test_only_direct_stable_promoted_groups_spend_the_checks_share(self):
        chosen = self.slice / ("chosen-4151-" + "a" * 24)
        self.weigh(chosen, 1000)
        self.rates[chosen] = 1
        self.assertEqual(self.facts(), (4, 2))   # no explicit idle state
        (chosen / "cpu.idle").write_text("0")
        for name in ("chosen-4151-" + "A" * 24, chosen.name[:-1], chosen.name + ".scope",
                     "chosen-0-" + "a" * 24, "chosen-acme-" + "a" * 24):
            other = self.slice / name
            self.weigh(other, 1000)
            (other / "cpu.idle").write_text("0")
        self.assertEqual(self.facts(), (5, 1))
        for file in ("cpu.idle", "cpu.weight", "cpu.stat"):
            path = chosen / file
            saved = path.rename(self.root / file)
            path.symlink_to(saved)
            self.assertEqual(self.facts(), (None, None) if file == "cpu.stat" else (4, 2))
            path.unlink()
            saved.rename(path)

        old = self.root / chosen.name
        def restore():
            chosen.unlink()
            old.rename(chosen)

        for idle in (1, 0):
            (chosen / "cpu.idle").write_text(str(idle))
            with self.after_last_read(restore):
                self.assertEqual(self.facts(during=lambda: chosen.symlink_to(chosen.rename(old)),
                                            cgroup_root=Path(os.path.relpath(self.cg))), (None, None))
        self.assertEqual(self.facts(during=lambda: shutil.copytree(chosen.rename(old), chosen)),
                         (None, None))
        self.assertEqual(self.facts(during=lambda: shutil.rmtree(chosen)), (None, None))
        chosen.symlink_to(old)
        self.assertEqual(self.facts(), (4, 2))

    def test_missing_peer_counter_does_not_hide_a_run_promotion(self):
        chosen = self.slice / ("chosen-4151-" + "b" * 24)
        alias = self.root / "alias"
        alias.symlink_to(self.cg)
        for idle in (0, 1):
            self.tree()
            self.weigh(chosen, 1 if idle else 1000)
            (chosen / "cpu.idle").write_text(str(idle))
            if idle:
                self.rates[chosen] = 1
            with self.after_last_read(lambda: self.weigh(self.run, MAX)):
                readings = self.sample(cgroup_root=alias, during=(lambda: shutil.rmtree(chosen)) if idle else None)
            self.assertEqual(self.older(readings), (6, 2, 2, 1))
            self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (None, None))

    def test_missing_pressure_does_not_hide_a_run_promotion(self):
        for weight, used in ((RUN_CPU_WEIGHT, 4), (MAX, 6)):
            with self.after_last_read(lambda: self.weigh(self.run, weight)):
                readings = self.sample(during=self.stalls.unlink)
            self.assertEqual(self.older(readings), (used, 2, None, None))
            self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (None, None))

    def test_peer_counters_must_stay_under_the_same_ancestors(self):
        self.tree("mid.slice/runs.slice")
        alias = self.root / "alias"
        alias.symlink_to(self.cg)
        peer = self.runs.parent / ("chosen-4151-" + "ab12" * 6)
        self.rates[peer] = 1
        read = host._usec_read

        def moved(path, *args, **kw):
            if path.name != peer.name or not self.clock:
                return read(path, *args, **kw)
            # Keep the peer's inode and restore the tree before the closing layout.
            saved = parent.rename(self.root / "saved")
            parent.mkdir()
            (saved / child.name).rename(child)
            try:
                return read(path, *args, **kw)
            finally:
                child.rename(saved / child.name)
                parent.rmdir()
                saved.rename(parent)

        for idle in (0, 1):
            self.weigh(peer, 1 if idle else 1000)
            (peer / "cpu.idle").write_text(str(idle))
            self.assertEqual(self.facts(cgroup_root=alias), (4 if idle else 5, 1))
            for child in (self.slice, self.runs.parent, peer):
                parent = child.parent
                with self.subTest(idle=idle, parent=parent), patch.object(host, "_usec_read", moved):
                    self.assertEqual(self.facts(cgroup_root=alias), (None, None))

    def test_failed_peer_listing_only_loses_the_shared_budget(self):
        iterdir = Path.iterdir

        def listing(path):
            if path == self.slice and (late is None or bool(self.clock) == late):
                raise PermissionError(path)
            return iterdir(path)

        for late in (False, True, None):
            with self.subTest(late=late), patch.object(Path, "iterdir", listing):
                self.weigh(self.run, RUN_CPU_WEIGHT)
                self.assertEqual(self.facts(), (None, None))
                with self.after_last_read(lambda: self.weigh(self.run, MAX)):
                    readings = self.sample()
                self.assertEqual(self.older(readings), (6, 2, 2, 1))
                self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (None, None))

    def test_priority_cannot_reclaim_a_sibling_outside_the_measured_slice(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))

        other = self.cg / "another.slice"
        busy = other / "busy.scope"
        self.weigh(other / "check.scope", host.KERNEL_WEIGHT_MAX)
        self.weigh(busy, RUN_CPU_WEIGHT)
        self.rates[busy] = 2
        (self.runs / busy.name).symlink_to(busy)
        linked = self.runs / "linked.scope"
        self.weigh(linked, RUN_CPU_WEIGHT)
        (linked / "cpu.stat").symlink_to(busy / "cpu.stat")
        for snapshot in ("", '{"slice_cpu_used":6}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            self.join(other / "check.scope")
            self.assertEqual(self.sample(sampled=not snapshot)["slice_cpu_used"], 6)
            self.join(self.check)
            self.assertEqual(self.sample()["slice_cpu_used"], 4)

    def test_sibling_walk_must_start_at_the_slice_that_supplied_the_total(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        alias = self.slice / "view"
        other = self.cg / "another.slice"
        busy = other / self.run.name
        self.weigh(busy, 1)
        self.rates.update({self.run: 0, other: 6, busy: 2})
        identity = host._cpu_identity(self.runs)
        yielding = host._yielding
        read = host._read_cgroup_file

        def point(group):
            alias.unlink(missing_ok=True)
            alias.symlink_to(group)

        def after_listing(*args, **kw):
            siblings = yielding(*args, **kw)
            point(other)
            return siblings

        def after_total(fd, name):
            text = read(fd, name)
            if name == "cpu.stat" and host._cpu_identity(None, fd) == identity:
                point(other)
            return text

        for snapshot in ("", '{"slice_cpu_used":6}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            point(self.runs)
            with patch.object(host, "_yielding", after_listing):
                self.assertEqual(self.sample(cpu_dir=alias)["slice_cpu_used"], 6)
            point(self.runs)
            with patch.object(host, "_read_cgroup_file", after_total):
                self.assertEqual(self.sample(lambda: point(self.runs), cpu_dir=alias)["slice_cpu_used"], 6)

    def test_priority_needs_the_same_sibling_inside_the_slice_at_both_reads(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))

        def move_parent():
            self.runs.symlink_to(self.runs.rename(self.cg / "other.slice"))

        for snapshot in ("", '{"slice_cpu_used":6}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            self.tree()
            (self.run / "cpu.stat").touch()
            for path in (self.run, self.run / "cpu.stat"):
                saved = path.rename(self.cg / path.name)
                path.symlink_to(saved)
                self.assertEqual(self.sample()["slice_cpu_used"], 6)

                def restore():
                    path.unlink()
                    saved.rename(path)
                self.assertEqual(self.sample(restore)["slice_cpu_used"], 6)
            self.assertEqual(self.sample(move_parent, cpu_dir=self.slice)["slice_cpu_used"], 8)

    def test_only_siblings_yielding_at_both_counter_reads_are_deducted(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        self.weigh(self.peer, 1)
        self.rates.update({self.peer: 1, self.peer / "cpu.pressure": 0})
        sample, read = host._sample_cpu, host._read_cgroup_file
        sibling = host._cpu_identity(self.run)

        def promoted(*args, **kw):
            self.weigh(self.run, MAX)
            return sample(*args, **kw)

        def start_delivery(fd, name):
            if name == "cpu.stat" and host._cpu_identity(None, fd) == sibling:
                self.weigh(self.run, MAX)
            return read(fd, name)

        def finish_delivery(fd, name):
            text = read(fd, name)
            if name == "cpu.stat" and host._cpu_identity(None, fd) == sibling:
                self.weigh(self.run, 1)
            return text

        for snapshot in ("", '{"slice_cpu_used":6}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            with patch.object(host, "_read_cgroup_file", finish_delivery):
                with patch.object(host, "_sample_cpu", promoted):
                    self.assertEqual(self.sample()["slice_cpu_used"], 5)
                self.assertEqual(self.sample(lambda: self.weigh(self.run, MAX))["slice_cpu_used"], 5)
            with patch.object(host, "_read_cgroup_file", start_delivery):
                self.assertEqual(self.sample(lambda: self.weigh(self.run, 1))["slice_cpu_used"], 5)
            self.weigh(self.run, 1)

    def test_caller_must_still_outrank_the_last_counter(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        self.enterContext(patch.object(gate.orch, "slice_cgroup", lambda: self.slice))
        self.enterContext(patch.object(gate.orch, "run_slice_cgroup", lambda: self.runs))
        self.enterContext(patch.object(host, "cpu_count", lambda: 2))
        self.enterContext(patch.object(host, "_affinity_cpus", lambda: 2))
        self.enterContext(patch.object(host.time, "sleep", self.advance))
        self.rates.update({self.cg: 1.5, self.slice: 1.5, self.runs: 1.5, self.run: 1})
        outside = self.slice / self.check.name
        self.weigh(outside, MAX)
        read, sibling = host._read_cgroup_file, host._cpu_identity(self.run)

        def after_counter(fd, name):
            text = read(fd, name)
            if self.clock and name == "cpu.stat" and host._cpu_identity(None, fd) == sibling:
                if change == "move":
                    self.join(outside)
                elif change == "demote":
                    self.weigh(self.check, MAX - 1)
            return text

        self.enterContext(patch.object(host, "_read_cgroup_file", after_counter))
        for snapshot in ("", '{"cpus":2,"slice_cpu_used":1.5}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            for change, expected in (("move", (1.5, 1)), ("demote", (1.5, 1)), (None, (0.5, 3))):
                self.join(self.check)
                self.weigh(self.check, MAX)
                self.advance(0)
                with self.subTest(snapshot=snapshot, change=change):
                    readings = gate._room_readings()
                    places = gate.derived_heavy_limit(readings, 0, job_cpus=0.5, job_mem_mb=1)
                    self.assertEqual((readings["slice_cpu_used"], places), expected)

    def test_final_observed_promotion_also_counts_in_usage(self):
        self.enterContext(patch.object(host, "cpu_count", lambda: 2))
        sample = host._sample_cpu

        def after_counters(*args, **kw):
            result = sample(*args, **kw)
            scope = self.run
            if rename:
                scope = self.run.rename(self.runs / "renamed.scope")
                self.peer.rename(self.run)     # a different top-weight scope takes the old name
            self.weigh(scope, weight)
            return result

        self.enterContext(patch.object(host, "_sample_cpu", after_counters))
        for weight, rename, expected in ((MAX, False, (1.5, 1)), (MAX, True, (1.5, 1)),
                                         (100, False, (1.5, 1)),    # back to the kernel default
                                         (1, True, (0.5, 3)), (RUN_CPU_WEIGHT + 1, False, (0.5, 3))):
            with self.subTest(weight=weight, rename=rename):
                self.tree()
                self.rates.update({self.cg: 1.5, self.slice: 1.5, self.runs: 1.5, self.run: 1})
                readings = self.sample()
                places = gate.derived_heavy_limit(readings, 0, job_cpus=0.5, job_mem_mb=1)
                self.assertEqual((readings["slice_cpu_used"], places), expected)
                self.assertEqual(self.older(readings)[1:], (0, 1, 1))
                self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (None, None))

    @contextmanager
    def after_last_read(self, action):
        read, pending = host._usec_read, 0

        def wrapped(*args, **kw):
            nonlocal pending
            result = read(*args, **kw)
            if not self.clock:
                pending += result[0] is not None
            else:
                pending -= 1
                if pending == 0:
                    action()
            return result

        with patch.object(host, "_usec_read", wrapped):
            yield
        self.assertEqual(pending, 0)

    def test_priority_survives_losing_access_after_the_last_read(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        for snapshot in ("", '{"slice_cpu_used":6}'):
            os.environ["AK_HOST_READINGS"] = snapshot
            try:
                with self.after_last_read(lambda: self.run.chmod(0)):
                    self.assertEqual(self.sample()["slice_cpu_used"], 4)
            finally:
                self.run.chmod(0o700)

    def test_priority_drops_deduction_when_weights_or_membership_change(self):
        os.environ.update(AK_CGROUP_ROOT=str(self.cg), AK_CGROUP_FILE=str(self.membership))
        rates = host._cpu_rates

        def before_sample(change):
            def run(*args, **kw):
                change()
                return rates(*args, **kw)
            return run

        def link_weight(group):
            target = self.root / "weight"
            target.write_text("1\n")
            (group / "cpu.weight").unlink()
            (group / "cpu.weight").symlink_to(target)

        snapshot_json = json.dumps(dict(cpus=20, slice_cpu_quota=7, outside_cpu_used=6, slice_cpu_used=6))
        for snapshot in ("", snapshot_json):
            os.environ["AK_HOST_READINGS"] = snapshot
            for change in (lambda: self.weigh(self.run, MAX), lambda: link_weight(self.run),
                           lambda: self.weigh(self.check, 1), lambda: self.join(self.peer)):
                self.tree()
                (self.runs / "cpu.max").write_text("700000 100000\n")
                with patch.object(host, "_cpu_rates", side_effect=before_sample(change)):
                    readings = self.sample()
                self.assertEqual(readings["slice_cpu_used"], 6)
                self.assertEqual(gate.derived_heavy_limit(readings, 0, job_cpus=0.5, job_mem_mb=1), 2)
                self.tree()
                self.assertEqual(self.sample(change)["slice_cpu_used"], 6)

            # Promoting one sibling still lets another lower-weighted sibling yield.
            self.tree()
            other = self.runs / "other.scope"
            self.weigh(other, 1)
            self.rates[other] = 1
            with patch.object(host, "_cpu_rates", side_effect=before_sample(lambda: self.weigh(self.run, MAX))):
                self.assertEqual(self.sample()["slice_cpu_used"], 5)

    def test_one_window_with_or_without_pressure(self):
        for runs, weight, window in (("runs.slice", 1, None), ("mid.slice/runs.slice", 0, 0.25)):
            self.tree(runs)
            self.weigh(self.run, weight)
            (self.runs / "cpu.max").write_text("700000 100000\n")
            with patch.object(host, "_cpu_weight", wraps=host._cpu_weight) as read:
                readings = self.sample(pressure_window=window)
            for scope in (self.check, self.peer, self.run):
                self.assertEqual([call.args[0] for call in read.call_args_list].count(scope), 2)
            self.assertEqual((readings["kept_cpu"], readings["seats_cpu_used"]), (4, 2))
            self.assertEqual(self.older(readings), (4, 2, 2, 1))
            self.assertEqual(readings["slice_cpu_quota"], 7)
            self.assertEqual(readings.get("cpu_pressure"), window and 5)
        ordinary = self.sample(priority=False)
        self.assertEqual(self.older(ordinary), (6, 2, 2, 1))
        self.assertFalse({"kept_cpu", "seats_cpu_used"} & ordinary.keys())
        self.weigh(self.peer, 0)
        self.rates[self.peer] = 1
        self.assertEqual(self.facts(), (None, None))
        self.rates[self.peer / "cpu.pressure"] = 0
        self.assertEqual(self.facts(), (3, 2))

    def test_only_direct_top_weight_callers_and_known_weights(self):
        for path, weight in ((self.check, 1), (self.check, "1_0"), (self.peer, "1_0"),
                             (self.run, "4_0")):
            self.tree()
            self.weigh(path, weight)
            self.assertEqual(self.facts(), (None, None))
        for weight in ("bad", -1, host.KERNEL_WEIGHT_MAX + 1):
            self.weigh(self.run, weight)
            self.assertEqual(self.facts(), (None, None))
        (self.run / "cpu.weight").unlink()
        self.assertEqual(self.facts(), (None, None))
        self.weigh(self.run, MAX)
        self.rates[self.slice] = 5
        self.assertEqual(self.facts(), (6, 0))
        for parent in (self.check, self.slice / "seats.slice"):
            self.weigh(parent / "nested.scope", MAX)
            self.join(parent / "nested.scope")
            self.assertEqual(self.facts(), (None, None))

    def test_membership_weights_and_identity_must_hold(self):
        def link(path):
            path.symlink_to(path.rename(self.root / path.name))
        pipe = self.root / "pipe"
        os.mkfifo(pipe)
        for change in (
                lambda: self.join(self.peer), lambda: self.weigh(self.check, 1),
                lambda: self.weigh(self.run, RUN_CPU_WEIGHT + 1), lambda: self.weigh(self.runs / "new", MAX),
                lambda: link(self.run / "cpu.stat"), lambda: link(self.stalls),
                lambda: link(self.check / "cpu.weight"), lambda: shutil.rmtree(self.peer),
                lambda: (self.cg / "cpu.stat").write_text("usage_usec 0\n"),
                lambda: (self.slice / "cpu.stat").write_text("usage_usec 2000000\n" * 2),
                lambda: (self.runs / "cpu.stat").write_bytes(b"\xff"),
                lambda: (self.run / "cpu.stat").write_text("usage_usec 2e6\n"),
                lambda: self.stalls.write_text("full avg10=0.00 total=2000000\n"),
                self.stalls.unlink, lambda: pipe.replace(self.stalls)):
            self.tree()
            self.assertEqual(self.facts(during=change), (None, None))
        for path in (self.run, self.check, self.peer, self.runs):
            self.tree()
            old = self.root / path.name
            self.assertEqual(self.facts(during=lambda: shutil.copytree(path.rename(old), path)),
                             (None, None))
            shutil.rmtree(path)
            path.symlink_to(old)
            self.assertEqual(self.facts(), (None, None))

    def test_stable_root_alias_and_retargeted_root(self):
        alias = self.root / "alias"
        def point(tree):
            alias.unlink(missing_ok=True)
            alias.symlink_to(tree)
        point(self.cg)
        parent = alias / self.slice.name
        paths = dict(cgroup_root=alias, slice_dir=parent, cpu_dir=parent / self.runs.name)
        self.assertEqual(self.facts(**paths), (4, 2))
        self.assertEqual(self.facts(cgroup_root=alias), (4, 2))

        foreign = shutil.copytree(self.cg, self.root / "foreign")
        with self.after_last_read(lambda: point(self.cg)):
            self.assertEqual(self.facts(during=lambda: point(foreign), **paths), (None, None))

        # Even the inodes stay the same when the tree moves with the link.
        other = self.root / "other"
        self.assertEqual(self.facts(during=lambda: point(self.cg.rename(other)), **paths), (None, None))

    def test_unrelated_slice_even_through_a_shared_link(self):
        other = self.cg / "other.slice"
        (other / "child").mkdir(parents=True)
        (other / "cpu.stat").write_text("usage_usec 0\n")
        link = self.slice / "child"
        link.symlink_to(other / "child")
        for parent in (other, link / ".."):
            self.assertEqual(self.facts(slice_dir=parent), (None, None))
        moved = self.runs.rename(other / self.runs.name)
        self.runs.symlink_to(moved)
        self.assertEqual(self.facts(), (None, None))

        def restore():
            self.runs.unlink()
            moved.rename(self.runs)
        self.assertEqual(self.facts(during=restore), (None, None))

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
