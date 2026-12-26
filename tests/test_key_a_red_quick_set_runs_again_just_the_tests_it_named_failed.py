"""A red quick set runs again just the tests it named failed.

When a reviewer's PASS runs the chosen tests and the first go exits non-zero naming failed tests
(`AK_FAILED`), its re-run is handed only those named tests rather than the whole chosen set.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose time record times `t/flaky.sh` and `t/ok.sh`, a landing on record red on both, a
change of prose alone is reviewed PASS on an idle host (AK_HOST_READINGS); its runner logs the
tests each go is handed, fails its first chosen go naming `t/flaky.sh` in `AK_FAILED`, passes its
second, and the change merges.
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

FLAKY, OK = "t/flaky.sh", "t/ok.sh"
# each go handed tests logs them on one line, space-separated
HANDED = every.NAMED.replace('echo "alone $*"', 'echo alone $(cat "$AK_ONLY")')
# fails on its first chosen go (marker beside suite.log, inside git storage) and passes after
FAIL_ONCE = ('mark="$(git rev-parse --git-common-dir)/flaky.seen"\n'
             '[ -z "${AK_ONLY:-}" ] || [ -f "$mark" ] || { : >"$mark"; exit 1; }\n')


class ARedQuickSetRunsAgainJustTheTestsItNamedFailed(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_a_red_chosen_go_hands_its_second_go_only_the_failed_test_and_merges(self):
        line = self.line(OK, **{"suite.sh": HANDED, FLAKY: FAIL_ONCE})
        line.home.env["AK_HOST_READINGS"] = json.dumps(every.BUSY)
        line.home.write(".agentkit/state/test-times-0123456789ab.json",
                        {FLAKY: 1, OK: 1, "t/slow.sh": 3})
        with contextlib.closing(sqlite3.connect(line.home.path / ".agentkit/history.db")) as db, db:
            db.execute("INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                       "VALUES ('fix-0', 'landing', 'tree', ?, 0, ?)", (FLAKY, time.time()))
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        goes = [sorted(run[1].split()) for run in line.runs() if run[0] == "alone"]
        self.assertEqual(goes, [[FLAKY, OK], [FLAKY], [FLAKY, OK]])


if __name__ == "__main__":
    unittest.main()
