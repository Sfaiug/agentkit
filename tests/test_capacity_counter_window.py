"""One CPU sample names the rates whose counters read exact at both ends of its one window and
did not step back (`steady`), and leaves every rate and stall reading as it was.  Offline: a tiny
cgroup tree the one patched sleep advances, and an injected clock."""

from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import host  # noqa: E402

TOP = 2 ** 64 - 1
STAT = "user_usec 7\nusage_usec {}\nnr_periods 0\n"      # unrelated rows beside it are ignored
FULL = ("some avg10=1.00 avg60=2.00 avg300=3.00 total={0}\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total={0}\n")
ROW = "full avg10=0.00 avg60=0.00 avg300=0.00 "
# Bodies whose count reads 2000000 as it always has, yet holds no exact kernel count.
AMBIGUOUS = [("cpu.stat", body) for body in (
    STAT.format(2000000) * 2, STAT.format(2000000) + " usage_usec 9\n", "usage_usecs 2000000\n",
    "usage_usec 2000000 1\n", "usage_usec 2000000\r\n", "usage_usec 2000000\rnr_periods 7\n",
    "usage_usec 2000000\fx\n", "nr_periods\nusage_usec 2000000\n", "usage_usec 2e6\n",
    "usage_usec 2_000_000\n", "usage_usec +2000000\n", "usage_usec \uff12000000\n",
)] + [("cpu.pressure", body) for body in (
    FULL.format(2000000) + "full\n", FULL.format(2000000) + "full: total=9\n",
    FULL.format(2000000) + ROW.replace(" ", "\t", 1) + "total=9\n",
    ROW + "total=1 total=2000000\n", ROW + "total =9 total=2000000\n",
    ROW + "subtotal=9 total=2000000\n", "full avg10=0.00 avg60=0.00 avg300 total=2000000\n",
    ROW + "total=2000000.0\n", ROW + "total=2000000\r\n",
    ROW + "total=2000000\rsome avg10=0.00 avg60=0.00 avg300=0.00 total=9\n",
)]
# Each counter's file, its body before and after the window (None: unread), the rate in cores
# over the two seconds measured (None: left out), and whether it is steady.
CASES = [
    ("cpu.stat", STAT.format(0), STAT.format(2000000), 1.0, True),
    ("cpu.pressure", FULL.format(0), FULL.format(2000000), 1.0, True),
    ("cpu.stat", STAT.format(TOP), STAT.format(TOP), 0.0, True),
    ("cpu.stat", STAT.format(TOP), STAT.format(TOP - 1), 0.0, False),     # equal only as floats
    ("cpu.stat", STAT.format(2 ** 53), STAT.format(2 ** 53 + 1), 1 / 2_000_000, True),
    ("cpu.stat", STAT.format(TOP - 1), STAT.format(TOP), 1 / 2_000_000, True),
    ("cpu.pressure", FULL.format(2 ** 53), FULL.format(2 ** 53 + 1), 1 / 2_000_000, True),
    ("cpu.stat", f"usage_usec {2 ** 53}\r\n", f"usage_usec {2 ** 53 + 1}\r\n", 1 / 2_000_000, False),
    ("cpu.stat", STAT.format(4000000), STAT.format(0), 0.0, False),       # reset: no use, as ever
    ("cpu.pressure", FULL.format(4000000), FULL.format(0), 0.0, False),
    ("cpu.stat", STAT.format(TOP + 1), STAT.format(TOP + 1), 0.0, False),
    ("cpu.stat", "usage_usec -2000000\n", STAT.format(0), 1.0, False),
    ("cpu.stat", "usage_usec nan\n", STAT.format(0), None, False),
    ("cpu.stat", STAT.format(0), "usage_usec inf\n", None, False),
    ("cpu.stat", None, STAT.format(0), None, False),
    ("cpu.stat", STAT.format(0), None, None, False),
    ("cpu.pressure", None, FULL.format(0), None, False),
    ("cpu.pressure", FULL.format(0), None, None, False),
    *((file, body, (STAT if file == "cpu.stat" else FULL).format(4000000), 1.0, False)
      for file, body in AMBIGUOUS),
    *((file, (STAT if file == "cpu.stat" else FULL).format(0), body, 1.0, False)
      for file, body in AMBIGUOUS),
]


class CounterWindow(unittest.TestCase):
    def setUp(self):
        self.cg = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix=".ak-test-counter-window-", dir=REPO)))
        self.reads = Counter()
        read_counter = host._read_counter

        def counted(path, *args):
            self.reads[path] += 1
            return read_counter(path, *args)
        self.enterContext(patch.object(host, "_read_counter", counted))

    def tree(self, cases, end):
        """Each case's group and the counter file it reads, written as it stands at that end."""
        groups = {}
        for index, (file, *bodies, _, _) in enumerate(cases):
            scope = self.cg / f"acme-{index}.scope"
            path = scope / file
            scope.mkdir(exist_ok=True)
            path.unlink(missing_ok=True)
            if bodies[end] is not None:
                path.write_text(bodies[end])
            groups[path if file == "cpu.pressure" else scope] = path
        return groups

    def test_steady_names_counters_read_exact_at_both_ends_and_rates_stay(self):
        groups = self.tree(CASES, 0)
        sleep = Mock(side_effect=lambda _: self.tree(CASES, 1))
        with patch.object(host.time, "sleep", sleep), \
                patch.object(host.time, "monotonic_ns",
                             side_effect=lambda: 12_000_000_000 if sleep.called else 10_000_000_000):
            rates = host._cpu_rates(list(groups), delay=0.1)
        sleep.assert_called_once_with(0.1)
        # One read of each counter at each end, and none after an unread first.
        self.assertEqual(self.reads, {groups[group]: 1 if before in (None, "usage_usec nan\n") else 2
                                      for group, (_, before, *_) in zip(groups, CASES)})
        self.assertEqual(rates, {group: rate for group, (*_, rate, _) in zip(groups, CASES)
                                 if rate is not None})
        self.assertEqual(rates.steady, {group for group, (*_, steady) in zip(groups, CASES)
                                        if steady})

    def test_stalls_keep_their_own_window_and_standalone_reads_stay(self):
        scope = self.cg / "acme.scope"
        host_pressure = self.cg / "pressure"
        scope.mkdir()

        def advance(usage, stalls):
            (scope / "cpu.stat").write_text(STAT.format(usage))
            host_pressure.write_text(FULL.format(stalls))
        advance(0, 100000)
        with patch.object(host.time, "sleep", side_effect=lambda _: advance(2000000, 300000)), \
                patch.object(host.time, "monotonic_ns",
                             side_effect=[10_000_000_000, 11_000_000_000, 12_000_000_000, 15_000_000_000]):
            rates, stalled = host._sample_cpu([scope], [host_pressure], 0.1)
        self.assertEqual((rates, rates.steady, stalled), ({scope: 1.0}, {scope}, 5.0))
        with patch.object(host.time, "sleep") as sleep:
            rates, stalled = host._sample_cpu([self.cg / "gone.scope"], [self.cg / "gone"])
        self.assertEqual((rates, rates.steady, stalled), ({}, set(), None))
        sleep.assert_not_called()
        # Alone, the parser reads the first row as it always has.
        (scope / "cpu.stat").write_text("usage_usec 5\nusage_usec 6\n")
        (scope / "cpu.pressure").write_text(FULL.format(3))
        self.assertEqual(host.cpu_held_usec(scope), 8.0)
        # Decoded as text always was: a locale without fullwidth digits leaves this one unread.
        (scope / "cpu.stat").write_text("usage_usec \uff12\n", encoding="utf-8")
        check = (f"import sys; sys.path.insert(0, {str(REPO)!r}); from agentkit import host; "
                 f"sys.exit(host._usec_read(host.Path({str(scope)!r})) != (None, None))")
        self.assertEqual(subprocess.run([sys.executable, "-c", check], env={
            **os.environ, "LC_ALL": "C", "PYTHONUTF8": "0"}).returncode, 0)


if __name__ == "__main__":
    unittest.main()
