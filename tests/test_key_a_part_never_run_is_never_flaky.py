"""A part a chosen go named as not there and not as run is never recorded as flaky.

A reviewer's PASS hands its chosen test files whole; a first go red by a part of one it named as
not there (`AK_NOT_THERE`) and failed (`AK_FAILED`), and by a test that then passes alone, keeps
only that test as flaky: the part never ran, and no change fixes it.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose time record times `t/flaky.sh` and `t/ok.sh`, a landing on record red on both, a
change of prose alone is reviewed PASS on an idle host (AK_HOST_READINGS); on its first chosen go
`t/flaky.sh` fails and `t/ok.sh` names its part `t/ok.sh::gone` as not there and failed, its
second go passes, and the change merges.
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

FLAKY, OK, GONE = "t/flaky.sh", "t/ok.sh", "t/ok.sh::gone"
# each holds a marker beside suite.log, inside git storage, so only a first chosen go is red
FIRST = ('mark="$(git rev-parse --git-common-dir)/{}.seen"\n'
         '[ -z "${{AK_ONLY:-}}" ] || [ -f "$mark" ] || {{ : >"$mark"; {} }}\n')
FAIL_ONCE = FIRST.format("flaky", "exit 1;")
GONE_ONCE = FIRST.format("gone", f'echo {GONE} >>"$AK_NOT_THERE"; echo {GONE} >>"$AK_FAILED";')


class APartNeverRunIsNeverFlaky(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_a_chosen_go_red_by_a_part_not_there_keeps_only_the_test_that_passed_after(self):
        line = self.line(OK, **{FLAKY: FAIL_ONCE, OK: GONE_ONCE})
        line.home.env["AK_HOST_READINGS"] = json.dumps(every.BUSY)
        line.home.write(".agentkit/state/test-times-0123456789ab.json",
                        {FLAKY: 1, OK: 1, "t/slow.sh": 3})
        history = line.home.path / ".agentkit/history.db"
        with contextlib.closing(sqlite3.connect(history)) as db, db:
            db.execute("INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                       "VALUES ('fix-0', 'landing', 'tree', ?, 0, ?)", (FLAKY, time.time()))
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        with contextlib.closing(sqlite3.connect(history)) as db:
            kept = db.execute("SELECT test, flaky FROM test_reds WHERE run_id = ? AND "
                              "kind = 'chosen'", (run_dir.name,)).fetchall()
        self.assertEqual(kept, [(FLAKY, 1)])


if __name__ == "__main__":
    unittest.main()
