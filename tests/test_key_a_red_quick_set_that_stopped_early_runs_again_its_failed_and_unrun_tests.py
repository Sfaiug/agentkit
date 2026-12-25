"""A red quick set that stopped early runs again its failed tests and those it never ran.

When a reviewer's PASS runs the chosen tests and the first go names some as run (`AK_RAN`), one
of them as failed (`AK_FAILED`), and exits non-zero before running the rest, as a runner stopping
at its first failure does, its re-run is handed the failed test and those it never reached.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose time record times `t/a.sh`, `t/b.sh` and `t/c.sh` at 1 s and `t/slow.sh` at 5 s, a
landing on record red on the first three, a change of prose alone is reviewed PASS on an idle host
(AK_HOST_READINGS); its runner logs the tests each go is handed, names `t/a.sh` and `t/b.sh` as
run and `t/b.sh` as failed on its first chosen go, exiting 1 before `t/c.sh`, passes its second,
and the change merges.
"""

import contextlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_every_change_lands_through_the_whole_suite as every

TESTS = A, B, C = "t/a.sh", "t/b.sh", "t/c.sh"
# each go handed tests logs them on one line; the first (marker beside suite.log) stops at `t/b.sh`
STOPS = every.NAMED.replace('echo "alone $*"', 'echo alone $(cat "$AK_ONLY")').replace(
    'tests=$(cat "$AK_ONLY")',
    'tests=$(cat "$AK_ONLY")\n  [ -f "$log.seen" ] || { : >"$log.seen"; '
    f'printf "%s\\n" {A} {B} >"$AK_RAN"; echo {B} >"$AK_FAILED"; exit 1; }}')


class ARedQuickSetThatStoppedEarlyRunsAgainItsFailedAndUnrunTests(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_a_red_chosen_go_that_stopped_early_hands_on_its_failed_and_unrun_tests(self):
        line = self.line(A, **{"suite.sh": STOPS, **dict.fromkeys(TESTS, "true\n")})
        line.home.env["AK_HOST_READINGS"] = json.dumps(every.BUSY)
        line.home.write(".agentkit/state/test-times-0123456789ab.json",
                        {**dict.fromkeys(TESTS, 1), "t/slow.sh": 5})
        with contextlib.closing(sqlite3.connect(line.home.path / ".agentkit/history.db")) as db, db:
            db.executemany("INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                           "VALUES ('fix-0', 'landing', 'tree', ?, 0, ?)",
                           [(test, time.time()) for test in (B, C)])
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        goes = [sorted(run[1].split()) for run in line.runs() if run[0] == "alone"]
        self.assertEqual(goes, [[A, B, C], [B, C], [A, B, C]])


if __name__ == "__main__":
    unittest.main()
