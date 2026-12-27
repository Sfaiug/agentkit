"""A run keeps when ak first stood behind a PASS of it, and on which commit, committed as ak does:
another reader sees it while the tests chosen behind that PASS still run, before any review row,
and `delivery_latency.measure` times the change from it whatever follows: the run stopped in
those tests, a resume, a repair approved on another commit, the change confirmed live.  A lost
first write leaves the review's own approval to count, an older history gains the columns and
keeps its earlier approvals, and a run history does not keep gains no row.  In-process
`roundloop.review` on test_delivery_approval.py's loop, ak's clock counting reads.
"""

from contextlib import closing
import math
import sqlite3
import threading
import unittest
from unittest.mock import patch

import test_delivery_approval as approval
from agentkit import config, history, run
from agentkit.delivery_latency import TARGETS, measure

CHOSEN = ("sh suite.sh", ["a.py"])


class Stopped(BaseException):
    """The run ends, as by a signal, while its chosen tests run."""


def measured(now):
    """The changes approved by `now` as a reader of history sees them then: (latencies, unfinished,
    deadlines)."""
    with closing(history._connect(readonly=True)) as db:
        found = measure(db, 0, math.inf, now)
    return found["latencies"], found["unfinished"], found["deadlines"]


def prove(run_id, finished_at, merge_sha, live_at):
    history.update_run(run_id, final_state="pass", finished_at=finished_at,
                       merge_sha=merge_sha, live_at=live_at)
    with closing(sqlite3.connect(history.path())) as db, db:
        db.execute("INSERT INTO checks (run_id, kind, command, tree, exit, started_at, finished_at) "
                   "VALUES (?, 'health', 'true', ?, 0, ?, ?)",
                   (run_id, merge_sha, finished_at, live_at))


class InFlight(approval.Approving):
    def setUp(self):
        super().setUp()
        history.update_run("fix-api", started_at=0)     # as ak's clock began
        self.approved = threading.Event()
        approve = history.approved

        def publish(*args, **kw):
            approve(*args, **kw)
            self.approved.set()

        self.enterContext(patch.object(history, "approved", publish))
        self.seen = []      # (now, first approval, review rows) another reader saw in the tests

    def behind(self, passed):
        def ran(*_args):
            self.assertTrue(self.approved.wait(15))
            now = self.clock.time()
            with closing(sqlite3.connect(f"{history.path().as_uri()}?mode=ro", uri=True)) as db:
                self.seen.append((now, db.execute("SELECT first_approved_at, first_approved_head "
                                                  "FROM runs WHERE run_id = 'fix-api'").fetchone(),
                                  db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]))
            if passed is None:
                raise Stopped
            return passed, "$ sh suite.sh\n[exit 1]"
        return ran

    def test_another_reader_sees_the_approval_while_its_chosen_tests_run(self):
        verdict, approved_at, head = self.review(approval.PASS, chosen=CHOSEN, passed=False)
        [(now, first, reviews)] = self.seen
        self.assertEqual((verdict, first, reviews), ("FAIL", (approved_at, self.head), 0))
        self.assertEqual((self.first(), head), (first, self.head))
        self.assertEqual(measured(now)[:2], ([], [now - approved_at]))
        # a measurement, never part of the run's status
        self.assertEqual(set(history.get("fix-api")) & {"first_approved_at", "first_approved_head"},
                         set())

    def test_a_run_stopped_in_its_tests_is_timed_from_that_approval_until_it_is_live(self):
        with self.assertRaises(Stopped):
            self.review(approval.PASS, chosen=CHOSEN, passed=None)
        [(_, first, _)] = self.seen
        approved_at = first[0]
        self.assertEqual((history.reviews(), self.first()), ({}, first))
        late = approved_at + TARGETS[-1]
        self.assertEqual(measured(late), ([], [TARGETS[-1]], {deadline: {"mature": 1, "live": 0}
                                                              for deadline in TARGETS}))
        history.start_run("fix-api", repo="acme")       # resumed, then repaired on a new commit
        (self.lp.wt / "api.py").write_text("answer = 42\n")
        run.git(self.lp.wt, "commit", "-am", "repair")
        self.lp.validation, self.lp.rnd = run.commit_identity(self.lp.wt), 2
        verdict, repaired_at, head = self.review(approval.PASS)
        self.assertEqual((verdict, head), ("PASS", self.lp.validation["head_sha"]))
        self.assertLess(approved_at, repaired_at)
        self.assertEqual(self.first(), first)
        history.update_run("fix-api", final_state="pass", live_at=late + 1)
        self.assertEqual(measured(late + 2)[:2], ([], [TARGETS[-1] + 2]))
        prove("fix-api", late, head, late + 1)
        self.assertEqual(measured(late + 2)[:2], ([TARGETS[-1] + 1], []))

    def test_a_lost_first_write_leaves_the_reviews_own_approval_to_count(self):
        approved, lost = history.approved, []

        def losing(*args, **kw):    # history cannot be written as ak stands behind the PASS
            with patch.object(history, "_connect", side_effect=sqlite3.OperationalError("disk I/O error")):
                lost.append(approved(*args, **kw))

        with patch.object(history, "approved", side_effect=losing):
            verdict, approved_at, _ = self.review(approval.PASS)
        self.assertEqual((verdict, lost, self.first()), ("PASS", [None], (None, None)))
        _, later, _ = self.review(approval.PASS, record=False)
        self.assertEqual(self.first(), (later, self.head))
        self.assertEqual(measured(later)[1], [later - approved_at])

    def test_an_older_history_gains_the_columns_and_keeps_its_earlier_approvals(self):
        self.enterContext(patch.object(config, "HOME", config.HOME.with_name("older")))
        config.HOME.mkdir()
        with closing(sqlite3.connect(history.path())) as db, db:
            for table, schema, migrations in (("runs", history.SCHEMA, history.MIGRATIONS),
                                              ("reviews", history.REVIEWS_SCHEMA,
                                               history.REVIEW_MIGRATIONS),
                                              ("checks", history.CHECKS_SCHEMA,
                                               history.CHECK_MIGRATIONS)):
                db.execute(schema)
                for name, kind in migrations:
                    if name not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")} | {
                            "first_approved_at", "first_approved_head"}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            db.executemany("INSERT INTO runs (run_id, repo, started_at, finished_at, final_state, "
                           "merge_sha, live_at) VALUES (?, 'acme', 0, ?, ?, ?, ?)",
                           (("fix-api", None, "running", None, None),
                            ("add-cache", 2, "pass", self.head, 3),
                            ("legacy", None, "pass", None, 3)))
            db.executemany("INSERT INTO reviews (run_id, review_id, approved_at, reviewed_head_sha) "
                           "VALUES (?, 'reviewer', 1, ?)",
                           (("add-cache", self.head), ("legacy", self.head)))
            db.execute("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                       "VALUES ('add-cache', 'health', ?, 0, 2, 3)", (self.head,))
        verdict, approved_at, _ = self.review(approval.PASS)
        self.assertEqual((verdict, self.first()), ("PASS", (approved_at, self.head)))
        self.assertEqual(self.first("add-cache"), (None, None))
        self.assertEqual(measured(approved_at + 2)[:2], ([2], [2, approved_at + 1]))

    def test_a_run_history_does_not_keep_gains_no_row(self):
        history.start_run("smoke", repo="agentkit-smoke")      # a suite's run, never recorded
        for run_id in ("smoke", "gone"):
            history.approved(run_id, 5, self.head)
            self.assertIsNone(history.get(run_id))


if __name__ == "__main__":
    unittest.main()
