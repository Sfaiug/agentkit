"""How many suite pieces start at once follows a piece's measured cost and the host's free CPU.

A repository's finished pieces leave their CPU cost behind, as each piece's box reported it,
the CPU its processes needed, and later pieces of that suite are sized by it; one with no
record starts from the estimate, or from what another suite has on record where it takes that.
CPU the host spends outside ak's slice -- ak's own menus, tick and live checks among it --
takes room the slice's quota would still promise.

Offline: temporary HOME, injected host readings and a fake cgroup tree; only the record and
wait tests run real boxes, whose CPU is counted in CPU seconds, never against a wall clock.
"""

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.clock import Clock
from agentkit import box, gate, host, worker
import test_suite_pieces as fixture

# 6 idle cores and memory for many more: 8 pieces at the starting 0.7 CPU, 5 at 1.2.
ROOMY = {"cpus": 8, "load": 0, "free_mb": 32000, "slice_cpu_quota": 7, "slice_cpu_used": 1,
         "outside_cpu_used": 0, "slice_memory_high_mb": 32000, "slice_memory_used_mb": 0}
# A fifth of a second of its own CPU, however long the host makes that take.
BURN = 'python3 -c "import time; any(iter(lambda: time.process_time() >= 0.2, True))"'


class SuitesFitTheMachine(unittest.TestCase):
    def setUp(self):
        fixture.SuitePieces.setUp(self)

    def started(self, readings):
        """How many pieces one run of the suite starts, without a turn and, halved, with one."""
        counts = set()
        for turn in ("0", ""):
            shards = []
            def boxed(cmd, limit, env, **_kw):
                shards.append(env["AK_SHARD"])
                return 0, "", False
            with patch.object(worker, "boxed", side_effect=boxed), \
                    patch.dict(os.environ, {"AK_MAX_RUNS": turn,
                                            "AK_HOST_READINGS": json.dumps(readings)}):
                ok, text = fixture.SuitePieces.check(self)
            self.assertTrue(ok, text)
            counts.add(len(shards) // (1 if turn else 2))
        self.assertEqual(len(counts), 1, counts)
        return counts.pop()

    def checkout(self, name):
        """A repository of its own: the temporary HOME sits inside agentkit's checkout."""
        repo = self.root / name
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        return repo

    def test_a_recorded_cost_fits_fewer_pieces_in_the_same_free_cpu(self):
        self.assertEqual(self.started(ROOMY), int(6 / gate.HEAVY_CPUS))
        path, _, _ = gate.suite_cost(fixture.SUITE, self.root, self.run_dir)
        gate.write_suite_cost(path, {"cpus": 1.2})
        self.assertEqual(self.started(ROOMY), int(6 / 1.2))

    def test_places_others_hold_count_at_what_their_pieces_cost(self):
        # 8 idle cores: four checks naming no pieces hold a place each at the initial 0.7, and
        # a suite whose piece costs 2 fits two beside them, in the 5.2 cores they leave.
        idle = {"cpus": 8, "load": 0, "free_mb": 32000}
        path, _, _ = gate.suite_cost(fixture.SUITE, self.root, self.run_dir)
        gate.write_suite_cost(path, {"cpus": 2.0})
        with patch.dict(os.environ, {"AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(idle)}), \
                patch.object(gate.time, "sleep", side_effect=AssertionError("two must fit")):
            for _ in range(4):
                self.addCleanup(gate._acquire_gate_turn(self.run_dir, self.root / "light.log",
                                                        None).release)
            hold = gate._acquire_gate_turn(self.run_dir, self.root / "pieces.log", None,
                                           fixture.SUITE, self.root)
            self.addCleanup(hold.release)
        self.assertEqual(len(hold.slots), 2)

    def test_a_place_taken_is_read_once_it_says_its_cost(self):
        # A check has taken two places on 8 idle cores and not yet said they cost 2 each: one
        # whose piece costs 0.7 reads them once said, and fits five beside them, not nine.
        idle = {"cpus": 8, "load": 0, "free_mb": 32000}
        held = []
        asker = threading.Thread(target=lambda: held.append(gate._acquire_gate_turn(
            self.run_dir, self.root / "pieces.log", None, fixture.SUITE, self.root)))
        with patch.dict(os.environ, {"AK_MAX_RUNS": "", "AK_HOST_READINGS": json.dumps(idle)}), \
                patch.object(gate.time, "sleep", side_effect=AssertionError("five must fit")):
            with gate._place_costs():
                taken = [gate.gate_lock(None, index).open("a") for index in range(2)]
                for slot in taken:
                    self.addCleanup(slot.close)
                    fcntl.flock(slot, fcntl.LOCK_EX)
                asker.start()
                asker.join(1)   # time for a check that read them unsaid to take nine
                for slot in taken:
                    gate._say_cost(slot, (2.0, 410))
            asker.join()
        self.assertEqual(len(held), 1)
        self.addCleanup(held[0].release)
        self.assertEqual(len(held[0].slots), 5)

    def test_a_place_that_fits_exactly_is_not_lost_to_float_dust(self):
        # 4 cores less two places at 0.8 leave three more at 0.8, though floats say 2.9999...
        room = {"cpus": 4, "load": 0, "free_mb": 32000}
        self.assertEqual(gate.derived_heavy_limit(room, 2, 0.8, others=[(0.8, 410)] * 2), 5)

    def test_a_repository_with_no_record_starts_from_the_estimate(self):
        path, _, _ = gate.suite_cost(fixture.SUITE, self.checkout("widget"), None)
        gate.write_suite_cost(path, {"cpus": 1.2})
        self.assertEqual(gate.suite_cost(fixture.SUITE, self.root, self.run_dir)[1:],
                         (gate.HEAVY_CPUS, gate.HEAVY_MEM_MB))
        self.assertEqual(self.started(ROOMY), int(6 / gate.HEAVY_CPUS))

    def test_a_suite_takes_only_the_measures_it_lacks_that_another_has(self):
        repo, rewritten = self.checkout("acme"), f"{fixture.SUITE} again"
        gate.inherit_suite_cost(rewritten, fixture.SUITE, repo)
        self.assertEqual(gate.suite_cost(rewritten, repo, None)[1:],
                         (gate.HEAVY_CPUS, gate.HEAVY_MEM_MB))
        gate.write_suite_cost(gate.suite_cost(fixture.SUITE, repo, None)[0],
                              {"cpus": 1.4, "mem_mb": 900})
        path = gate.suite_cost(rewritten, repo, None)[0]
        gate.write_suite_cost(path, {"cpus": 2.0, "quiet": [5]})
        gate.inherit_suite_cost(rewritten, fixture.SUITE, repo)
        self.assertEqual(gate.read_suite_cost(path), {"cpus": 2.0, "quiet": [5], "mem_mb": 900})

    def test_cpu_used_outside_the_slice_lowers_the_count(self):
        # 8 cores less 4 outside leave the slice 4 of its quota's 7; it uses 1 of them.
        busy = {**ROOMY, "outside_cpu_used": 4}
        self.assertEqual(self.started(busy), int(3 / gate.HEAVY_CPUS))
        self.assertLess(self.started(busy), self.started(ROOMY))

    def test_the_host_reading_counts_cpu_outside_the_slice(self):
        root = self.root / "cgroups"
        part = root / "agentkit.slice"
        part.mkdir(parents=True)
        proc = self.root / "proc"
        proc.mkdir()
        (proc / "meminfo").write_text("MemAvailable: 33554432 kB\nMemTotal: 33554432 kB\n")
        (proc / "loadavg").write_text("0 0 0\n")

        def sleep(_delay):
            # one second of the host using 5 cores, 1 of them the slice's
            (root / "cpu.stat").write_text("usage_usec 5000000\n")
            (part / "cpu.stat").write_text("usage_usec 1000000\n")
        for quota in ("700000 100000\n", "max 100000\n"):
            with self.subTest(quota=quota):
                (part / "cpu.max").write_text(quota)
                for directory in (root, part):
                    (directory / "cpu.stat").write_text("usage_usec 0\n")
                clock = Clock(Mock(side_effect=sleep))
                clock.monotonic_ns = lambda: 101_000_000_000 if clock.sleep.called else 100_000_000_000
                with patch.dict(os.environ, {"AK_HOST_READINGS": ""}), \
                        patch.object(host, "time", clock), patch.object(host, "PROC", proc), \
                        patch.object(host, "cpu_count", return_value=8):
                    readings = host.host_readings(cgroup_file=self.root / "no-cgroup",
                                                  cgroup_root=root, slice_dir=part)
                self.assertAlmostEqual(readings["slice_cpu_used"], 1)
                self.assertAlmostEqual(readings["outside_cpu_used"], 4)
                self.assertEqual(gate.derived_heavy_limit(readings, running=0),
                                 int(3 / gate.HEAVY_CPUS))

    def test_finished_pieces_leave_their_cost_behind(self):
        # Each piece burns once itself and once in a server it leaves running, as the line's
        # checker runs it: no run record, so no run cgroup, only the boxes' own reports.
        burnt = "burnt-${AK_SHARD%/*}"
        suite = (f"({BURN}; touch {burnt}; sleep 60) >/dev/null 2>&1 & {BURN}; "
                 f"until [ -e {burnt} ]; do sleep 0.1; done # AK_SHARD")
        repo = self.checkout("acme")
        reported, real = [], box.cpu_seconds
        def cpu_seconds(out_dir):
            reported.append(real(out_dir))
            return reported[-1]
        path, cpus, _ = gate.suite_cost(suite, repo, None)
        self.assertNotIn("cpus", gate.read_suite_cost(path))
        with patch.object(box, "cpu_seconds", side_effect=cpu_seconds):
            ok, text = gate.run_done_when([suite], repo, self.root / "line.log", set(),
                                          limit=600, heavy=True)
        self.assertTrue(ok, text)
        self.assertEqual(len(reported), text.count("--- AK_SHARD="))
        self.assertTrue(all(spent >= 0.4 for spent in reported), reported)
        measured = gate.read_suite_cost(path)["cpus"]
        self.assertGreaterEqual(measured, cpus)
        self.assertEqual(gate.suite_cost(suite, repo, None)[1], measured)

    def test_a_box_counts_what_its_processes_waited_for_a_core(self):
        # Two burners share one core for the three seconds each runs: while one burns the other
        # waits, so the box's first two looks each find two threads with work.  By the clock, not
        # by what each spent: burners of a second each ended as the second look came, which then
        # found them or not (11 Nov 2026: red on a calm host, green on a busy one).
        core = min(os.sched_getaffinity(0))
        burn = (f"import os, time; os.sched_setaffinity(0, {{{core}}}); "
                "end = time.monotonic() + 3; any(iter(lambda: time.monotonic() >= end, True)); "
                "open(os.environ['N'], 'w'); time.sleep(60)")
        command = (f"for N in 1 2; do N=$N python3 -c {burn!r} >/dev/null 2>&1 & done; "
                   "until [ -e 1 ] && [ -e 2 ]; do sleep 0.1; done")
        cpu = []
        with patch.dict(os.environ, {"AK_HOST_READINGS": ""}):
            code, text, _ = worker.boxed(["bash", "-c", command], 600, env=dict(os.environ),
                                         cwd=str(self.root), activity=self.root / "activity",
                                         cpu=cpu)
        self.assertEqual(code, 0, text)
        # One core gives little over three seconds in three: four are spent and waited.
        self.assertGreaterEqual(cpu[0][0], 4)


if __name__ == "__main__":
    unittest.main()
