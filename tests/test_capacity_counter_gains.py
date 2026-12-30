"""Equal CPU use and full wait across two busy scopes must admit a run."""

from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_capacity_finite_counter import write_pressure, write_stat
from agentkit import gate, host

WINDOW_NS = 100_094_430
RATE = 1.2817296626795318


class CounterGains(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runs = self.root / "runs.slice"
        self.scopes = (self.runs / "fix-api.scope", self.runs / "add-retry.scope")
        for scope in self.scopes:
            scope.mkdir(parents=True)
            (scope / "cpu.weight").write_text("1\n")

    def sample(self, used, waited, extra):
        def write(end):
            for i, scope in enumerate(self.scopes):
                write_stat(scope, used[i][end])
                wait = waited[i][end]
                if end and i == 0 and extra:
                    wait = Decimal(wait) + extra
                write_pressure(scope / "cpu.pressure", full=wait)

        write(0)
        with patch.object(host.time, "monotonic_ns", side_effect=[0] * 4 + [WINDOW_NS] * 4):
            return host._cpu_usage(None, self.root, self.root, self.runs, False, during=lambda: write(1))

    def test_rounding_cannot_hide_why_the_gate_waited(self):
        for used, waited in ((0.01, 0.02), (0.03, 0.1), (1.281729, 1.281730)):
            self.assertEqual(gate._starved_reason(dict(building_cpu_used=used, building_cpu_waited=waited)),
                             ("waiting for the runs' CPU · runs spent more time waiting than running", "cpu"))
        self.assertEqual(gate._starved_reason(dict(building_cpu_used=1, building_cpu_waited=3)),
                         ("waiting for the runs' CPU · 3 cores waiting, 1 running", "cpu"))

    def test_equal_gains_and_one_more_microsecond_waiting(self):
        # 90310.9 + 37983.1 and 64147 + 64147 both total 128294 microseconds.
        first = ("0.0", "90310.9")
        second = ("1728000000000.9375", "1728000037984.0375")
        split = (first, second)
        halves = (("1728000000000.222", "1728000064147.222"),
                  ("1234000000588.325", "1234000064735.325"))

        def scientific(pair):
            return [[f"{Decimal(value):E}" for value in counter] for counter in pair]

        for label, a, b in (
                ("decimal", split, halves),
                ("scientific", scientific(split), scientific(halves)),
                ("underflow", (("1e-99999999999999999999", "90310.9"), second), halves),
                ("padded", (("1.5" + "0" * 5000, "90312.4"), second), halves)):
            for used, waited in ((a, b), (b, a)):
                for extra in (0, 1):
                    with self.subTest(label=label, split_wait=waited is a, extra=extra):
                        readings = self.sample(used, waited, extra)
                        self.assertEqual(gate._starved_reason(readings)[1], "cpu" if extra else None)
                        self.assertEqual(readings["building_cpu_used"], RATE)
                        self.assertEqual(readings["building_cpu_waited"],
                                         (128_294 + extra) * 1000 / WINDOW_NS)


if __name__ == "__main__":
    unittest.main()
