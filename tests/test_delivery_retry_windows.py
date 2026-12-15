"""A full landing check's retries are the reruns its run flagged on its head in its row range."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import history, landing_history, landing_report

WINDOW = ("acme-main", 10, 20)


class RetryWindows(unittest.TestCase):
    def setUp(self, encoding="UTF-8"):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(history, "path", return_value=Path(folder) / "history.db"))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(f"PRAGMA encoding='{encoding}'")
            db.execute(landing_history.SCHEMA)
        self.db = self.enterContext(closing(history._connect()))     # the current schema

    def decision(self, after, through, *, line=WINDOW[0], run="fix-api", head="head",
                 decision="check", outcome="pass", finished=15):
        return self.db.execute(
            "INSERT INTO landing_decisions (line, run_id, tree_sha, head_sha, decision, outcome, "
            "finished_at, after_check, through_check) VALUES (?, ?, 'tree', ?, ?, ?, ?, ?, ?)",
            (line, run, head, decision, outcome, finished, after, through)).lastrowid

    def check(self, *, run="fix-api", tree="head", kind="landing", narrow=1, rerun=1,
              command="AK_SHARD=2/4 python3 suite.py", requested=1, started=2):
        return self.db.execute(
            "INSERT INTO checks (run_id, tree, kind, narrow, rerun, command, requested_at, "
            "started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run, tree, kind, narrow, rerun, command, requested, started)).lastrowid

    def retries(self, **limits):
        """What the landing report reads on its read-only connection under `limits`, counting
        the SQLite instructions it takes in `steps`."""
        self.db.commit()
        self.steps = 0

        def step():
            self.steps += 1
        with closing(history._connect(readonly=True)) as db:
            db.execute("SELECT 1 FROM sqlite_master").fetchall()     # the schema, read once
            for name, value in limits.items():
                db.setlimit(getattr(sqlite3, f"SQLITE_LIMIT_{name}"), value)
            db.set_progress_handler(step, 1)
            return landing_report.retries(db, WINDOW)

    def test_a_completed_check_is_a_full_check_of_the_line_finished_in_the_window(self):
        self.assertEqual(self.retries(), [])                # none recorded, not unknown
        for requested, fields in enumerate((
                dict(finished=10), dict(finished=20, outcome="fail"), dict(outcome="over"),
                dict(finished=9.5), dict(finished=20.5), dict(finished=None),
                dict(line="acme-main-2"), dict(line="acme"), dict(decision="narrow"),
                dict(decision="hold"), dict(outcome="short"), dict(outcome=None))):
            row = self.check(requested=requested)
            self.decision(row - 1, row, **fields)
        self.assertEqual(self.retries(), [(0, 2), (1, 2), (2, 2)])

    def test_a_rerun_is_the_landing_check_its_run_flagged_on_the_head_whatever_it_ran(self):
        first = self.check(requested=0)                     # the lower bound is exclusive
        for command in ("make check", None, b"\xff"):
            self.check(command=command)
        for fields in (dict(kind="chosen"), dict(kind="tip"), dict(narrow=0), dict(narrow=None),
                       dict(rerun=0), dict(tree="tree"), dict(tree="other"), dict(run="fix-web"),
                       dict(run="fix-api "), dict(run="FIX-API")):
            self.check(requested=9, **fields)
        self.check(requested=None, started="soon")
        last = self.check(requested=3, started=2.5)
        self.check(requested=9)                             # past the range
        self.decision(first, last)
        self.assertEqual(self.retries(), [(1, 2)] * 3 + [(None, None), (3, 2.5)])

    def test_overlapping_ranges_count_a_rerun_once(self):
        rows = [self.check(requested=n) for n in range(4)]
        for after, through in ((rows[1], rows[3]), (rows[0], rows[2]), (rows[0], rows[2])):
            self.decision(after, through)
        self.assertEqual(self.retries(), [(1, 2), (2, 2), (3, 2)])

    def test_damaged_bounds_or_identities_name_nothing_even_where_the_check_matches(self):
        for encoding in ("UTF-8", "UTF-16le", "UTF-16be"):
            self.setUp(encoding)
            self.check(requested=9)                         # rowid 1
            for after, through in ((None, 1), (0, None), (-1, 1), (0.5, 1), (0, 1.5), (b"", 1)):
                self.decision(after, through)
            malformed = "fix\ud800".encode(encoding, "surrogatepass").hex()
            for value in ("NULL", "CAST('fix' AS BLOB)", "''", "' \t'", "'fix'||char(0)",
                          f"CAST(x'{malformed}' AS TEXT)"):
                for decided, checked in (("run_id", "run_id"), ("head_sha", "tree")):
                    row = self.check(requested=9)
                    decision = self.decision(row - 1, row)
                    self.db.execute(f"UPDATE checks SET {checked}={value} WHERE rowid=?", (row,))
                    self.db.execute(f"UPDATE landing_decisions SET {decided}={value} "
                                    "WHERE rowid=?", (decision,))
            row = self.check()
            self.decision(row - 1, row)
            self.assertEqual(self.retries(), [(1, 2)], encoding)

    def test_a_query_sqlite_cannot_read_leaves_the_retries_unknown(self):
        for run in ("fix-api", "fix-" + "a" * 200):
            row = self.check(run=run)
            self.decision(row - 1, row, run=run)
        self.assertEqual(self.retries(LENGTH=100), None)      # never the first alone
        self.assertEqual(self.retries(SQL_LENGTH=100), None)
        self.assertEqual(self.retries(VDBE_OP=20), None)
        for breaks, mends in (("DROP INDEX checks_run_id",
                               "CREATE INDEX checks_run_id ON checks(run_id)"),
                              ("ALTER TABLE checks RENAME COLUMN narrow TO narrowed",
                               "ALTER TABLE checks RENAME COLUMN narrowed TO narrow"),
                              ("ALTER TABLE landing_decisions RENAME TO decisions",
                               "ALTER TABLE decisions RENAME TO landing_decisions")):
            self.db.execute(breaks)
            self.assertEqual(self.retries(), None, breaks)
            self.db.execute(mends)
        self.assertEqual(self.retries(), [(1, 2)] * 2)

    def test_the_read_grows_with_the_reruns_not_the_checks_after_stale_statistics(self):
        def steps(reruns, analysed):
            self.setUp()
            mine = range(5000, 15000, 10000 // reruns)
            self.decision(mine[0] - 1, mine[-1])
            for _ in range(40):
                self.decision(None, None, decision="hold")

            def add(rows):
                self.db.executemany("INSERT INTO checks (rowid, run_id, tree, kind, narrow, rerun) "
                                    "VALUES (?, ?, 'head', 'landing', 1, 1)",
                                    ((row, "fix-api" if row in mine else f"fix-{row % 7}")
                                     for row in rows))
            # Statistics from when holds outnumbered checks, all of this run, taken after its
            # first rerun or all of them; 20,000 checks of other runs came after, before, among
            # and after its reruns.
            add(mine[:analysed])
            self.db.execute("ANALYZE")
            add(mine[analysed:])
            add(row for row in range(1, 20001 + reruns) if row not in mine)
            self.assertEqual(self.retries(), [(None, None)] * reruns)
            return self.steps

        for analysed in (1, 500):
            few, many = steps(5, analysed), steps(500, analysed)
            self.assertGreater(many, 10 * few, (analysed, few, many))


if __name__ == "__main__":
    unittest.main()
