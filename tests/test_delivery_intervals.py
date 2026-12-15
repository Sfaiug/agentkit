"""Read-only delivery interval reader over temporary SQLite history snapshots."""

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import delivery_intervals, history, landing_history

LINE_A, LINE_B = ".merge-aaaa1111.lock", ".merge-bbbb2222.lock"
H1, H2, H3, H4, H5 = ("1" * 40, "2" * 40, "3" * 40, "4" * 64, "5" * 40)
WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
          sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE}


def _add_cols(db, table, cols):
    have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    for name, kind in cols:
        if name not in have:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def sample(run_id, start, end, first=None, last=None, merged=None, live=None):
    return {"run_id": run_id, "check_started_at": start, "check_finished_at": end,
            "first_approved_at": first, "last_approved_at": last,
            "merge_observed_at": merged, "live_at": live}


class DeliveryIntervalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.n = 0

    @contextmanager
    def db_fixture(self, *, optional=True, landing=True, reviews=True, live_col=True):
        self.n += 1
        path = Path(self.tmp.name) / f"h{self.n}.db"
        with closing(sqlite3.connect(path)) as db:
            for ddl in (history.SCHEMA, history.PHASES_SCHEMA, history.CHECKS_SCHEMA):
                db.execute(ddl)
            _add_cols(db, "runs", [m for m in history.MIGRATIONS if live_col or m[0] != "live_at"])
            if reviews:
                db.execute(history.REVIEWS_SCHEMA)
                _add_cols(db, "reviews", history.REVIEW_MIGRATIONS)
            if landing:
                db.execute(landing_history.SCHEMA)
            if optional:
                _add_cols(db, "runs", (("merge_observed_at", "REAL"),))
                if reviews:
                    _add_cols(db, "reviews", (("approved_at", "REAL"), ("reviewed_head_sha", "TEXT")))
            yield db, path
            db.commit()

    def read(self, path, line, since, now, *, row_factory=None):
        def guard(action, table, *_rest):
            bad = action in WRITES or (action == sqlite3.SQLITE_READ and table in ("checks", "phases"))
            return sqlite3.SQLITE_DENY if bad else sqlite3.SQLITE_OK

        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = row_factory
            db.set_authorizer(guard)
            return delivery_intervals.samples(db, line, since, now)

    def add_run(self, db, rid, *, repo="acme", started=100, finished=None, merged=None, live=None):
        cols = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
        vals = {"run_id": rid, "repo": repo, "started_at": started, "finished_at": finished,
                "merge_observed_at": merged, "live_at": live}
        keep = [(k, v) for k, v in vals.items() if k in cols]
        db.execute(f"INSERT INTO runs ({','.join(k for k, _ in keep)}) VALUES ({','.join('?' * len(keep))})",
                   [v for _, v in keep])

    def add_rev(self, db, rid, rev, *, approved=None, head=None, verdict="PASS"):
        db.execute("INSERT INTO reviews (run_id, review_id, verdict, approved_at, reviewed_head_sha) "
                   "VALUES (?,?,?,?,?)", (rid, rev, verdict, approved, head))

    def add_dec(self, db, line, rid, members, batch, s, f, *, dec="check", out="pass", head=H3):
        raw = json.dumps(members) if isinstance(members, list) else members
        db.execute("INSERT INTO landing_decisions (line, run_id, head_sha, members, batch_size, "
                   "decision, started_at, finished_at, outcome) VALUES (?,?,?,?,?,?,?,?,?)",
                   (line, rid, head, raw, batch, dec, s, f, out))

    def test_line_context_suffix_shared_check_and_window(self):
        with self.db_fixture() as (db, path):
            for rid in ("ctx", "r1", "r2", "lo", "hi", "other", "noncov"):
                self.add_run(db, rid, repo="acme", started=90)
            db.execute("INSERT INTO checks (run_id, kind, started_at, finished_at) VALUES ('r1','landing',120,140)")
            db.execute("INSERT INTO phases (run_id, phase, started_at, ended_at) VALUES ('r1','review',95,105)")
            self.add_rev(db, "r1", "rev1", approved=110, head=H1)
            self.add_rev(db, "r2", "rev1", approved=115, head=H2)
            self.add_dec(db, LINE_A, "r2", ["ctx", "r1", "r2"], 2, 120, 140)
            self.add_dec(db, LINE_B, "other", ["other"], 1, 120, 140)
            for dec, out, s, f in (("hold", None, 120, 140), ("probe", "pass", 120, 140),
                                   ("narrow", "pass", 120, 140), ("check", "fail", 120, 140),
                                   ("check", "short", 120, 140), ("check", None, 120, 140),
                                   ("check", "pass", 80, 99), ("check", "pass", 190, 201)):
                self.add_dec(db, LINE_A, "noncov", ["noncov"], 1, s, f, dec=dec, out=out)
            self.add_dec(db, LINE_A, "lo", ["lo"], 1, 95, 100, out="over")
            self.add_dec(db, LINE_A, "hi", ["hi"], 1, 190, 200)
        got = self.read(path, LINE_A, 100, 200, row_factory=sqlite3.Row)
        self.assertEqual(got, [sample("lo", 95.0, 100.0), sample("r1", 120.0, 140.0, 110.0, 110.0),
                               sample("r2", 120.0, 140.0, 115.0, 115.0), sample("hi", 190.0, 200.0)])

    def test_retries_different_heads_and_two_checked_revisions(self):
        with self.db_fixture() as (db, path):
            self.add_run(db, "r1", started=100, merged=205, live=220)
            self.add_rev(db, "r1", "rev1", approved=110, head=H1, verdict="FAIL")
            self.add_rev(db, "r1", "rev2", approved=None, head=H1, verdict="FAIL")
            self.add_rev(db, "r1", "rev3", approved=118, head=H2, verdict="PASS")
            self.add_dec(db, LINE_A, "r1", ["r1"], 1, 120, 140, head=H3)
            self.add_rev(db, "r1", "rev4", approved=160, head=H4, verdict="FAIL")
            self.add_dec(db, LINE_A, "r1", ["r1"], 1, 180, 200, out="over", head=H5)
            self.add_rev(db, "r1", "rev5", approved=210, head=H5, verdict="PASS")
        self.assertEqual(self.read(path, LINE_A, 100, 300), [sample("r1", 180.0, 200.0, 110.0, 160.0, 205.0, 220.0)])
        self.assertEqual(self.read(path, LINE_A, 100, 150), [sample("r1", 120.0, 140.0, 110.0, 118.0)])

    def test_delayed_live_and_outstanding_delivery(self):
        with self.db_fixture() as (db, path):
            self.add_run(db, "delayed", started=100, finished=145, merged=145, live=900)
            self.add_run(db, "live_only", started=100, finished=145, merged=None, live=850)
            self.add_run(db, "pending", started=100, finished=145, merged=145, live=None)
            self.add_run(db, "unmerged", started=100, finished=None, merged=None, live=None)
            self.add_dec(db, LINE_A, "unmerged", ["delayed", "live_only", "pending", "unmerged"], 4, 120, 140)
        got = {r["run_id"]: (r["merge_observed_at"], r["live_at"]) for r in self.read(path, LINE_A, 100, 1000)}
        self.assertEqual(got, {"delayed": (145.0, 900.0), "live_only": (None, 850.0),
                               "pending": (145.0, None), "unmerged": (None, None)})

    def test_malformed_rows_and_facts_isolated(self):
        with self.db_fixture() as (db, path):
            self.add_run(db, "good", started=100, merged=150, live=160)
            self.add_run(db, "bad_facts", started=100, merged=130, live=180)
            self.add_run(db, "bad_order", started=100, merged=160, live=150)
            self.add_run(db, "future", started=100, merged=500, live=600)
            self.add_run(db, "before_run", started=150, merged=160, live=170)
            for rid in ("good", "bad_facts", "bad_order", "future", "before_run"):
                self.add_dec(db, LINE_A, rid, [rid], 1, 120, 140)
            for rev, at, head in (("ok", 110, H1), ("none", 112, None), ("empty", 112, ""),
                                  ("zero", 112, "0" * 40), ("word", 112, "HEAD"), ("early", 90, H2),
                                  ("late", 125, H2), ("str", "bad", H2), ("inf", float("inf"), H2)):
                self.add_rev(db, "bad_facts", rev, approved=at, head=head)
            for args in (("bad", "{bad", 1, 120, 140), ("bad", "{}", 1, 120, 140), ("bad", [], 1, 120, 140),
                         ("bad", ["bad", "bad"], 2, 120, 140), ("bad", ["", "bad"], 1, 120, 140),
                         ("bad", [1, "bad"], 1, 120, 140), ("bad", ["bad"], 0, 120, 140),
                         ("bad", ["bad"], 2, 120, 140), ("bad", ["bad"], 1.5, 120, 140),
                         ("ctx", ["ctx", "bad"], 1, 120, 140), ("bad", ["bad"], 1, 150, 140),
                         ("bad", ["bad"], 1, 0, 140), ("bad", ["bad"], 1, float("-inf"), 140)):
                self.add_dec(db, LINE_A, *args)
        got = {r["run_id"]: r for r in self.read(path, LINE_A, 100, 200)}
        self.assertEqual(got, {
            "good": sample("good", 120.0, 140.0, None, None, 150.0, 160.0),
            "bad_facts": sample("bad_facts", 120.0, 140.0, 110.0, 110.0, None, 180.0),
            "bad_order": sample("bad_order", 120.0, 140.0, None, None, 160.0, None),
            "future": sample("future", 120.0, 140.0)})
        self.assertEqual(self.read(path, LINE_A, 200, 100), [])
        self.assertEqual(self.read(path, "", 100, 200), [])

    def test_absent_fields_missing_run_and_legacy_databases(self):
        with self.db_fixture(optional=False) as (db, current):
            self.add_run(db, "r1", started=100, finished=145, live=180)
            self.add_dec(db, LINE_A, "ghost", ["r1", "ghost"], 2, 120, 140)
        self.assertEqual(self.read(current, LINE_A, 100, 200),
                         [sample("ghost", 120.0, 140.0), sample("r1", 120.0, 140.0, live=180.0)])
        with self.db_fixture(optional=False, landing=False) as (_, no_landing):
            pass
        self.assertEqual(self.read(no_landing, LINE_A, 100, 200), [])
        with self.db_fixture(optional=False, reviews=False, live_col=False) as (db, minimal):
            self.add_run(db, "old", started=100, finished=145)
            self.add_dec(db, LINE_A, "old", ["old"], 1, 120, 140)
        self.assertEqual(self.read(minimal, LINE_A, 100, 200), [sample("old", 120.0, 140.0)])


if __name__ == "__main__":
    unittest.main()
