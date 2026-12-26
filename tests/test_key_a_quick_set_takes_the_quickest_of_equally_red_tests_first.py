"""Among tests that stopped as many landings, the quick set takes the quickest first.

Tests tied on how many landings they stopped are ordered quickest first by recorded time, then by
name, so a slow test whose name sorts earlier does not crowd out a quick one on a tight allowance.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose `tests:` line names no `AK_SHARD`, with two timed tests `t/a.sh` (300 s) and `t/b.sh`
(2 s) each red on one landing, a change of prose alone is reviewed PASS on an idle host
(AK_HOST_READINGS) and merges, its runner logging the tests each go of it is handed.
"""

import contextlib
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_every_change_lands_through_the_whole_suite as every

RULES = every.RULES.replace(every.SUITE, "sh suite.sh")
# each go handed tests names them on one line, in the order handed
HANDED = every.NAMED.replace('echo "alone $*"', 'echo alone $(cat "$AK_ONLY")')
TIMES = {"t/a.sh": 300, "t/b.sh": 2}


class AQuickSetTakesTheQuickestOfEquallyRedTestsFirst(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_equally_red_tests_hand_the_quickest_first(self):
        line = self.line("t/a.sh", **{"AGENTS.md": RULES, "suite.sh": HANDED,
                                      **{name: "true\n" for name in TIMES}})
        line.home.write(".agentkit/state/test-times-0123456789ab.json", TIMES)
        with contextlib.closing(sqlite3.connect(line.home.path / ".agentkit/history.db")) as db, db:
            db.execute("INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                       "VALUES ('fix-0', 'landing', 'tree', 't/b.sh', 0, ?)", (time.time(),))
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        self.assertEqual([run for run in line.runs() if run[0] == "alone"],
                         [("alone", "t/b.sh")])


if __name__ == "__main__":
    unittest.main()
