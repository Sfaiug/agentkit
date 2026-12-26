"""Each CPU use, full wait and `some` stall counter is timed from its own read's return, so a slow
read, parse or check of one cannot skew another, and sums across their intervals stay exact.
Offline: a temporary cgroup tree whose counters follow an injected clock as they are read."""

from fractions import Fraction
from itertools import product
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import gate, host  # noqa: E402
from agentkit.run import RUN_CPU_WEIGHT  # noqa: E402

MS = 1_000_000
ROW = "avg10=0.00 avg60=0.00 avg300=0.00 total={0}\n"
NAMES = ("slice_cpu_used", "outside_cpu_used", "building_cpu_used", "building_cpu_waited",
         "cpu_pressure", "kept_cpu", "seats_cpu_used")


class Parsed(str):
    """Counter text whose parse first calls `stall`."""
    def splitlines(self, *args):
        self.stall()
        return super().splitlines(*args)


class CounterTime(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(
            tempfile.TemporaryDirectory(prefix=".ak-test-", dir=REPO))).resolve()
        self.slice, self.membership = self.root / "cg/acme.slice", self.root / "cgroup"
        self.runs = self.slice / "runs.slice"
        check, fix, api = (self.runs / f"{name}.scope" for name in ("check", "fix", "api"))
        for scope, weight in ((check, host.CPU_WEIGHT_MAX), (fix, 1), (api, RUN_CPU_WEIGHT)):
            scope.mkdir(parents=True)
            (scope / "cpu.weight").write_text(f"{weight}\n")
        (self.root / "pressure").mkdir()
        self.membership.write_text("0::/acme.slice/runs.slice/check.scope\n")
        # Cores each counter gains, on a CPU in cpu.stat and alike for `some` and `full` in PSI.
        self.cores = {self.root / "cg/cpu.stat": 6, self.slice / "cpu.stat": 4, self.runs / "cpu.stat": 3.2,
                      fix / "cpu.stat": 0.5, api / "cpu.stat": 0.7, fix / "cpu.pressure": 0.4,
                      api / "cpu.pressure": 0.8, self.runs / "cpu.pressure": 0.3,
                      check / "cpu.pressure": 0.1, self.root / "pressure/cpu": 0.2}
        self.slow, self.lost, self.real = (None, None, None), (), host._read_regular

    def pause(self):
        if self.late:     # the first check or parse after a counter's read stalls
            self.now, self.late = self.now + 75 * MS, False

    def read(self, name, dir_fd, *args):
        self.pause()
        path = Path(os.readlink(f"/proc/self/fd/{dir_fd}"), name) if dir_fd is not None else Path(name)
        if path not in self.cores:
            return self.real(name, dir_fd, *args)
        self.reads[path] = at = self.reads.get(path, 0) + 1
        if (path, at) in self.lost:
            return None
        when = self.slow[2] if self.slow[:2] == (path, at) else None
        if when == "read":
            self.now += 75 * MS
        total = 1_000_000 + round(self.cores[path] * self.now / 1000)
        path.write_text(f"usage_usec {total}\n" if path.name == "cpu.stat"
                        else f"some {ROW}full {ROW}".format(total))
        text = Parsed(self.real(name, dir_fd, *args))
        text.stall, self.late = self.pause, when == "after"
        return text

    def sample(self, priority=False, during=False):
        self.now, self.late, self.reads = 0, False, {}
        wait = Mock(side_effect=lambda *_: setattr(self, "now", self.now + 100 * MS))
        with patch.object(host, "_read_regular", self.read), patch.object(host, "PROC", self.root), \
                patch.object(host.time, "monotonic_ns", lambda: self.now), \
                patch.object(host.time, "sleep", wait):
            readings = host._cpu_usage(self.membership, self.root / "cg", self.slice, self.runs, priority,
                                       None if during else 0.1, during=wait if during else None)
        self.assertEqual(wait.call_args_list, [call() if during else call(0.1)])
        # One read of each counter at each end, and none after an unread first.
        self.assertEqual(self.reads, {path: 2 - ((path, 1) in self.lost) for path in self.reads})
        return readings

    def test_a_slow_read_parse_or_check_of_one_counter_skews_no_other(self):
        for priority, during, path, at, when in product(
                (False, True), (False, True), self.cores, (1, 2), ("read", "after")):
            with self.subTest(priority=priority, during=during, slow=path, at=at, when=when):
                self.slow = path, at, when
                readings = self.sample(priority, during)
                # Use and wait both 1.2 cores, as 0.5 + 0.7 and 0.4 + 0.8 over different intervals.
                self.assertEqual([readings.get(name) for name in NAMES], [
                    2.0 if priority else 3.2, 2.0, 1.2, 1.2, None if during else 30.0,
                    *((2.0, 0.8) if priority else (None, None))])
                self.assertEqual(gate._starved_reason(readings), (None, None))

    def test_a_failed_read_leaves_out_only_its_own_counter(self):
        self.lost = {(self.runs / "api.scope/cpu.stat", 2), (self.runs / "cpu.pressure", 1)}
        # A NUL in the check's membership leaves its own stalls unread, never the host's.
        self.membership.write_text("0::/acme.slice/runs.slice/check\0.scope\n")
        readings = self.sample()
        self.assertEqual([readings.get(name) for name in NAMES], [3.2, 2.0, None, None, 20.0, None, None])

    def test_sums_across_intervals_round_once_from_the_exact_total(self):
        def combine(plus, minus=(), clamp=False, rates=None):
            sampled = host._Rates(rates or dict.fromkeys(range(len(plus) + len(minus)), 0.0))
            sampled.deltas = dict(enumerate((*plus, *minus)))
            return host._combine_rates(sampled, range(len(plus)), range(len(plus), len(sampled)), clamp=clamp)

        rng = random.Random(5783)
        for size in (1, 2, 3, 5, 1000):
            # A legacy decimal's gain is over a power of ten as well as its interval.
            parts = [(rng.randrange(10 ** 12), rng.randrange(1, 10 ** 11) * 10 ** rng.randrange(4))
                     for _ in range(size)]
            cut = rng.randrange(size + 1)
            exact = sum(Fraction(1000 * gain, ns) * (1 if i < cut else -1) for i, (gain, ns) in enumerate(parts))
            for clamp in (False, True):
                self.assertEqual(combine(parts[:cut], parts[cut:], clamp),
                                 max(float(exact), 0.0) if clamp else float(exact), (size, clamp))
        # Past a float, the rates themselves add.
        self.assertEqual(combine([(10 ** 400, 1), (1, 1)], rates={0: 2.0, 1: 0.5}), 2.5)
        self.assertEqual(combine([], [(10 ** 400, 1)], clamp=True), 0.0)


if __name__ == "__main__":
    unittest.main()
