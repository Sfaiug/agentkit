"""The board times a change live no earlier than its first passing live probe completed, where an
older follower stamped ak's receipt (`live_at`) as the probe began: `delivery_latency.measure`
takes the later of the receipt and the first completed passing `health` check of that very run
and merge (in either case) from the run's finish through `now`, and leaves a receipt without that
proof, or from before the merge, unfinished.  A run keeping neither its merge nor a probe, and a
history lacking merges or probes, stay unfinished; stale statistics never make a short window read
every check.

Offline: a sandbox HOME with its own history database, git answering nothing.
"""

from contextlib import ExitStack, closing
import math
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import test_delivery_latency as latency
from agentkit import config, history, scoreboard
from agentkit.delivery_latency import measure

NOW = 1_800_000_000
HEAD, MERGE, REPAIR, ZERO = "a" * 40, "c" * 40, "d" * 64, "0" * 40
GARBLED = "CAST(X'FF' AS TEXT)"     # text Python cannot decode
# A check after its approval: (started, finished, exit, tree, kind), a pass of the merge unless named.
CHECK = (None, None, 0, MERGE, "health")
# Each change approved an hour after the one before and merged a second after its approval:
# (run, its receipt, merge, its checks, seconds from approval to live, None for unfinished).
CASES = (
    ("early", 55, MERGE, [(57, 61)], 61),                   # misses the minute its receipt met
    ("boundary", 290, MERGE, [(291, 300)], 300),            # exactly five minutes
    ("stamped-late", 30, MERGE, [(20, 25)], 30),            # a receipt after its probe stays
    ("capitals", 10, MERGE.upper(), [(11, 20)], 20),        # the same commit, spelled otherwise
    ("receipt-first", 0, MERGE, [(11, 12)], None),          # a receipt from before its merge
    ("duplicate", 10, MERGE, [(5, 8, 1), (11, 20), (30, 40)], 20),
    ("no-success", 10, MERGE, [(11, 12, 1), (13, 40, None)], None),
    ("in-flight", 10, MERGE, [(11, None)], None),
    ("future", 10, MERGE, [(11, 10 ** 6)], None),           # completes after now
    ("pre-merge", 10, MERGE, [(-5, 12)], None),
    ("wrong-kind", 10, MERGE, [(11, 12, 0, MERGE, "landing")], None),
    ("wrong-sha", 10, MERGE, [(11, 12, 0, REPAIR)], None),
    ("zero-sha", 10, ZERO, [(11, 12, 0, ZERO)], None),
    ("unordered", 10, MERGE, [(20, 15), (11, "soon"), (11, math.inf), (-math.inf, 12)], None),
    ("unmarked", None, MERGE, [(11, 12)], None),            # a probe alone is no receipt
    ("legacy", 42, None, [], None),                         # keeping neither merge nor probe
    ("unmerged", 42, None, [(43, 44)], None),               # a probe, but no merge it proves
    ("batch", 3, MERGE, [(4, 9)], 9),
    ("batch-2", 3, MERGE, [], None),        # landed with batch, sharing its merge and command
)


def approved(n):
    return NOW - 3600 * (len(CASES) - n)


class Proof(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-delivery-proof-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"HOME": str(root), "NO_COLOR": "1"}))
        for target, name, value in ((config, "HOME", root / ".agentkit"), (config, "RUNS", root / ".agentkit/runs"),
                                    (config, "REPO", root / "toolkit"), (scoreboard, "_git", lambda *a, **kw: None),
                                    (scoreboard.time, "time", lambda: NOW),
                                    (config, "load", lambda *a, **kw: {"models": {}, "providers": {}})):
            stack.enter_context(patch.object(target, name, value))

    def delivered(self, run_id, at, receipt, merge, checks, *, change=None, state="pass"):
        """A run approved at `at`, merged as `merge` a second later, with its receipt and checks
        in seconds after `at`."""
        history.start_run(run_id, repo="acme", started_at=at - 10, change=change)
        history.update_run(run_id, final_state=state, finished_at=at + 1, merge_sha=merge,
                           live_at=None if receipt is None else at + receipt)
        history.record_review(run_id, "review", harness="claude", model=None, blocking=0, followup=0,
                              note=0, round=1, verdict="PASS", approved_at=at, reviewed_head_sha=HEAD)
        with closing(sqlite3.connect(history.path())) as db, db:
            for started, finished, exit, tree, kind in (check + CHECK[len(check):] for check in checks):
                db.execute("INSERT INTO checks (run_id, kind, command, tree, exit, started_at, finished_at) "
                           "VALUES (?, ?, 'curl -f https://acme.example/health', ?, ?, ?, ?)",
                           (run_id, kind, tree, exit, *(at + t if type(t) in (int, float) else t
                                                       for t in (started, finished))))

    def current(self):
        return scoreboard.compute(NOW)["delivery"][0]

    def test_each_change_is_live_at_its_receipt_or_its_proof_completed_whichever_is_later(self):
        for n, (run_id, receipt, merge, checks, _) in enumerate(CASES):
            self.delivered(run_id, approved(n), receipt, merge, checks)
        self.assertEqual(self.current(), {
            "latencies": [9, 20, 20, 30, 61, 300],
            "unfinished": sorted(NOW - approved(n) for n, (*_, took) in enumerate(CASES) if took is None),
            "completed": {"count": 6, "median": 25.0, "p90": 300, "p95": 300, "max": 300},
            "deadlines": {60: {"mature": 19, "live": 4}, 300: {"mature": 19, "live": 6}}})
        # malformed rows of no run, or of one keeping its merge, prove nothing and spoil nothing
        before = self.current()
        with closing(sqlite3.connect(history.path())) as db, db:
            for run_id in ("'early'", "'gone'", GARBLED):
                db.execute("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                           f"VALUES ({run_id}, 'health', {', '.join([GARBLED] * 4)})")
        self.assertEqual(self.current(), before)

    def test_a_repair_is_live_by_its_own_merges_proof_never_its_failed_attempts(self):
        at = NOW - 3600
        self.delivered("fix-api", at, 5, MERGE, [(6, 7)], state="fail")      # proved live, then failed
        self.delivered("fix-api-2", at + 100, 50, REPAIR, [(55, 70, 0, REPAIR)], change="fix-api")
        self.assertEqual(self.current()["latencies"], [170])

    def test_a_run_finished_before_it_started_proves_nothing(self):
        self.delivered("fix-api", NOW - 3600, 10, MERGE, [(11, 12)])
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE runs SET finished_at = started_at - 1")
        self.assertEqual(self.current()["unfinished"], [3600])

    def test_a_short_window_seeks_its_runs_checks_whatever_the_statistics_say(self):
        self.delivered("fix-api", NOW - 3600, 10, MERGE, [(11, 12)])
        self.delivered("legacy", NOW - 3600, 10, None, [])
        self.delivered("unprobed", NOW - 3600, 10, MERGE, [])
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("ANALYZE")       # while checks holds one row

        def steps():
            ticks = []
            with closing(sqlite3.connect(history.path())) as db:
                db.set_progress_handler(lambda: ticks.append(1), 100)
                found = measure(db, NOW - 7200, math.inf, NOW)
                self.assertEqual((found["latencies"], found["unfinished"]), ([12], [3600, 3600]))
            return len(ticks)

        small = steps()
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executemany("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                           "VALUES (?, 'health', ?, 0, 1, 2)", ((f"old-{n}", MERGE) for n in range(10000)))
        self.assertLess(steps(), 4 * (small + 1))

    def test_an_older_history_without_proof_columns_leaves_receipts_unfinished(self):
        # a history lacking probes, merges, or any proof column keeps the approval cohort unfinished
        for absent, proven in ((("checks",), False), (("merge_sha",), False), (("live_at",), False),
                               (("runs.finished_at",), False), (("checks.tree",), False), ((), True)):
            with self.subTest(absent=absent), closing(latency.snapshot(*absent)) as db:
                latency.run(db, "fix-api", 990, live=1055, prove=False)
                latency.approve(db, "fix-api", 1000)
                if "runs.finished_at" not in absent:
                    db.execute("UPDATE runs SET finished_at = 1001")
                if "merge_sha" not in absent:
                    db.execute("UPDATE runs SET merge_sha = ?", (MERGE,))
                if "checks" not in absent:
                    row = {"run_id": "fix-api", "kind": "health", "tree": MERGE, "exit": 0,
                           "started_at": 1057, "finished_at": 1061}
                    if "checks.tree" in absent:
                        del row["tree"]
                    db.execute(f"INSERT INTO checks ({', '.join(row)}) "
                               f"VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))
                db.execute("PRAGMA query_only = ON")
                found = measure(db, latency.SINCE, latency.UNTIL, latency.NOW)
                self.assertEqual((found["latencies"], found["unfinished"], found["deadlines"]),
                                 ([61], [], {60: {"mature": 1, "live": 0}, 300: {"mature": 1, "live": 1}})
                                 if proven else
                                 ([], [1100], {60: {"mature": 1, "live": 0}, 300: {"mature": 1, "live": 0}}))


if __name__ == "__main__":
    unittest.main()
