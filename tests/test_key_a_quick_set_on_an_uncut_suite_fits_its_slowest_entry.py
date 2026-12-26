"""A quick set on an uncut suite fits in its slowest entry's time.

A project whose `tests:` line names no `AK_SHARD` has no landing piece time to size its round's
quick set; its allowance is its slowest recorded entry's time rather than the whole record.

Black-box, on the fixtures of tests/test_key_every_change_lands_through_the_whole_suite.py: in a
project whose `tests:` line names no `AK_SHARD`, with three timed tests `t/a.sh` (10 s, 3 red
landings), `t/b.sh` (40 s, 2) and `t/c.sh` (30 s, 1), a change of prose alone is reviewed PASS on
an idle host (AK_HOST_READINGS) and merges, its runner logging the tests each go of it is handed.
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
TIMES = {"t/a.sh": 10, "t/b.sh": 40, "t/c.sh": 30}
REDS = {"t/a.sh": ("fix-1", "fix-2"), "t/b.sh": ("fix-0", "fix-1"), "t/c.sh": ("fix-0",)}


class AQuickSetOnAnUncutSuiteFitsItsSlowestEntry(unittest.TestCase):
    line, start, until = (vars(every.EveryChangeLandsThroughTheWholeSuite)[name]
                          for name in ("line", "start", "until"))

    def test_an_uncut_suite_hands_the_tests_that_fit_its_slowest_entry(self):
        line = self.line("t/a.sh", **{"AGENTS.md": RULES, "suite.sh": HANDED,
                                      **{name: "true\n" for name in TIMES}})
        line.home.write(".agentkit/state/test-times-0123456789ab.json", TIMES)
        now = time.time()
        with contextlib.closing(sqlite3.connect(line.home.path / ".agentkit/history.db")) as db, db:
            db.executemany(
                "INSERT INTO runs (run_id, repo, final_state) VALUES (?, ?, 'pass')",
                [(run, line.rig.name) for run in ("fix-1", "fix-2")])
            db.executemany(
                "INSERT INTO test_reds (run_id, kind, tree, test, flaky, at) "
                "VALUES (?, 'landing', 'tree', ?, 0, ?)",
                [(run, test, now) for test, runs in REDS.items() for run in runs])
        run_dir = self.start(line, every.PROSE)
        self.until(run_dir, lambda state: state.get("merged"))
        self.assertEqual(sorted(t for run in line.runs() if run[0] == "alone"
                                for t in run[1].split()), ["t/a.sh", "t/c.sh"])


if __name__ == "__main__":
    unittest.main()
