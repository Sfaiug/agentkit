"""Status puts confirmed target failures ahead of flaky repairs in the landing line.

Three runs wait in the line to land on main, and a repair of main, whose record holds the
`repair` ak gives it, joined after them: `ak run status` reads the repair first in line and
the others behind it in join order.  Green deliveries stay ahead in tested stack order.

Black-box: the runs are records written by hand where ak keeps them, and the program `AK_BIN`
names runs from outside through tests/fixtures/akbin.py; this test fails against `/bin/false`.
"""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_key_waiting_run_says_where_it_waits import lock, record, wait_lines

WAITING = ["20261116-1001-fix-api", "20261116-1002-fix-docs", "20261116-1003-fix-ui"]
REPAIR = "20261116-1004-repair-main"
FLAKY = "20261116-1005-repair-clock"
PLACES = "1st 2nd 3rd 4th 5th 6th 7th".split()


class RepairIsFirstInItsLine(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.now = time.time()
        for minute, run in enumerate(WAITING, start=1):
            self.join(run, minute)
        self.join(REPAIR, 4, repair={"target": "main", "command": "python3 tests/test_widget.py"})

    def join(self, run, minute, wait=None, **fields):
        record(self.home, run, state="waiting", base="origin/main", target="origin/main",
               started_at=self.now - 3600, round_summaries=[{}], **fields,
               waiting_on={"line": lock("main"), "joined": self.now - 600 + 60 * minute,
                           **(wait or {})})

    def assertPlaces(self, waiting, *, green=()):
        done = self.home.ak("run", "status")
        self.assertEqual(done.code, 0, done.err)
        said = wait_lines(done.out)
        for run, place in zip([*green, *waiting], PLACES):
            reason = ("waiting for an earlier change" if run in green[1:] else
                      "waiting to merge" if run in green else "waiting")
            self.assertEqual(said.get(run), [f"{reason} · {place} in line to land on main"], run)

    def test_the_repair_that_joined_last_is_first(self):
        self.assertPlaces([REPAIR, *WAITING])

    def test_green_deliveries_stay_ahead_of_it_in_stack_order(self):
        head, tail = WAITING[2], WAITING[0]
        self.join(head, 3, wait={"land": "a" * 40})
        self.join(tail, 1, wait={"land": "b" * 40, "after": {head: "a" * 40}})
        self.assertPlaces([REPAIR, WAITING[1]], green=(head, tail))

    def test_the_confirmed_failure_leads_earlier_and_later_flaky_repairs(self):
        timer, alarm = "20261116-1006-repair-timer", "20261116-1007-repair-alarm"
        for run, minute, file in ((alarm, 1, "alarm"), (timer, 1, "timer"), (FLAKY, 5, "clock")):
            self.join(run, minute, repair={"target": "main", "command": f"tests/test_{file}.py",
                                           "flaky": self.now - 900})
        self.assertPlaces([REPAIR, timer, alarm, FLAKY, *WAITING])


if __name__ == "__main__":
    unittest.main()
