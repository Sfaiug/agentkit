"""Delivery observations and intervals over temporary SQLite history snapshots."""

from contextlib import closing, contextmanager
import json, sqlite3, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, delivery_intervals, history, landing_history, record, watch
from fixtures.sandbox import Sandbox

LINE_A, LINE_B = ".merge-aaaa1111.lock", ".merge-bbbb2222.lock"
H1, H2, H3, H4, H5 = ("1" * 40, "2" * 40, "3" * 40, "4" * 64, "5" * 40)
WRITES = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
          sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_DROP_TABLE}


def _add_cols(db, table, cols):
    have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    for name, kind in cols:
        if name not in have: db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def sample(run_id, start, end, first=None, last=None, merged=None, live=None):
    return {"run_id": run_id, "check_started_at": start, "check_finished_at": end,
            "first_approved_at": first, "last_approved_at": last, "merge_observed_at": merged, "live_at": live}


class MergeObservation(Sandbox):
    def setUp(self):
        super().setUp()
        self.start("fix-api")

    def start(self, name):
        self.directory = config.RUNS / name
        self.directory.mkdir()
        history.start_run(self.directory.name, repo="acme", started_at=1)
        self.state = dict(run_id=self.directory.name, repo="acme", state="running",
                          delivery_sha=H1, review=dict(verdict="PASS", head_sha=H1))

    def saved(self):
        with closing(history._connect(readonly=True)) as db:
            return db.execute("SELECT merge_observed_at, live_at FROM runs WHERE run_id=?",
                              (self.directory.name,)).fetchone()

    def join(self, at=10):
        with patch.object(record.time, "time", return_value=at):
            record.save_state(self.directory, dict(self.state, state="waiting",
                                                   waiting_on={"line": "line", "joined": 10}))

    @contextmanager
    def one_write(self, at):
        with patch.object(record.time, "time", return_value=at), \
                patch.object(history, "_write", wraps=history._write) as writer:
            yield
        writer.assert_called_once()

    def assert_merge(self, observed, seconds, phases):
        self.assertEqual(self.saved(), (observed, None))
        self.assertEqual(history.get(self.directory.name)["merge_wait_seconds"], seconds)
        self.assertEqual(history.phases(self.directory.name),
                         [dict(phase="merge wait", started_at=a, ended_at=b) for a, b in phases])

    def test_interruption_after_the_wait_commit_keeps_the_observation(self):
        self.join()
        write = history._write

        def interrupt(*args, **kwargs):
            write(*args, **kwargs)
            raise record.StopRequested("interrupted after history commit")

        with patch.object(record.time, "time", return_value=25), \
                patch.object(history, "_write", side_effect=interrupt) as writer, \
                self.assertRaises(record.StopRequested):
            record.save_state(self.directory, dict(self.state, merged=True))
        writer.assert_called_once()
        self.assertTrue(record.read_state(self.directory)["merged"])
        self.assert_merge(25, 15, [(10, 25)])

    def test_reviewed_line_exit_writes_once_even_when_saved_again(self):
        self.join()
        merged = dict(self.state, merged=True)
        with self.one_write(25):
            record.save_state(self.directory, merged)
        with patch.object(history, "_write", wraps=history._write) as writer:
            record.save_state(self.directory, merged)
        writer.assert_not_called()
        self.assert_merge(25, 15, [(10, 25)])

    def test_unreviewed_exit_and_failed_review_check_still_count_the_wait(self):
        self.join()
        with self.one_write(25):
            record.save_state(self.directory, dict(self.state, merged=True, review=None))
        self.assert_merge(None, 15, [(10, 25)])
        self.join(30)
        with self.one_write(35), patch.object(delivery_intervals, "reviewed_merge", side_effect=RuntimeError):
            record.save_state(self.directory, dict(self.state, merged=True))
        self.assert_merge(None, 20, [(10, 25), (30, 35)])

    def test_bad_line_start_cannot_cost_a_reviewed_merge(self):
        for i, start in enumerate(("bad", True, float("nan"), -2**63, 2**63, 10**400)):
            with self.subTest(start=start):
                self.start(f"fix-{i}")
                self.join(start)
                with self.one_write(25):
                    record.save_state(self.directory, dict(self.state, merged=True))
                self.assert_merge(25, 0, [])

    def test_clock_reversal_keeps_the_line_start_and_counts_zero_seconds(self):
        self.join(30)
        with self.one_write(25):
            record.save_state(self.directory, dict(self.state, merged=True))
        self.assert_merge(25, 0, [(30, 30)])

    def test_only_first_save_of_reviewed_merge_counts(self):
        record.save_state(self.directory, self.state)
        with self.one_write(25), record.record(self.directory) as state:
            state["merged"] = True
        self.assert_merge(25, 0, [])
        with patch.object(history, "_write", wraps=history._write) as write:
            record.save_state(self.directory, state)
            write.assert_not_called()
        for merged in (False, True):
            record.save_state(self.directory, dict(state, merged=merged))
        self.assertEqual(self.saved(), (25, None))
        self.assertNotIn("merge_observed_at", history.get(self.directory.name))
        self.assertNotIn("merge_observed_at", record.read_state(self.directory))

    def test_only_the_reviewed_delivery_counts(self):
        for changes in (dict(merge_note="PR #8 merged by the maintainer", merge_sha=H2),
                        dict(foreign=True), dict(delivery_conflict=True), dict(delivery_sha=H2),
                        dict(review=["PASS"]), dict(review=dict(verdict="FAIL", head_sha=H1)),
                        dict(review=dict(verdict="PASS", head_sha=H1, no_review=True)),
                        dict(checks_only=True), dict(reviewers=[]), dict(policy={"review_rounds": 0}),
                        dict(merged=1), dict(run_id="other")):
            with self.subTest(changes=changes):
                record.save_state(self.directory, dict(self.state, merged=False))
                record.save_state(self.directory, {**self.state, "merged": True, **changes})
                self.assertEqual(self.saved(), (None, None))

    def test_matching_invalid_heads_and_later_corrections_are_not_evidence(self):
        for head in ("0" * 40, "A" * 64, "abc123", None):
            with self.subTest(head=head):
                record.save_state(self.directory, self.state)
                record.save_state(self.directory, dict(self.state, merged=True, delivery_sha=head,
                                                       review=dict(verdict="PASS", head_sha=head)))
                record.save_state(self.directory, dict(self.state, merged=True))
                self.assertEqual(self.saved(), (None, None))

    def test_failed_measurement_still_wakes_live_probe(self):
        record.save_state(self.directory, self.state)
        self.state.update(merged=True, health={"command": "true"})
        with patch.object(history, "_write", side_effect=RuntimeError) as write, \
                patch.object(watch, "start_live_probe") as wake:
            record.save_state(self.directory, self.state)
        write.assert_called_once()
        wake.assert_called_once_with(self.directory)
        self.assertTrue(record.read_state(self.directory)["merged"])
        self.assertEqual(self.saved(), (None, None))


class DeliveryIntervalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.n = tempfile.TemporaryDirectory(), 0
        self.addCleanup(self.tmp.cleanup)

    @contextmanager
    def db_fixture(self, *, optional=True, landing=True, reviews=True, live_col=True, encoding=None):
        self.n += 1
        path = Path(self.tmp.name) / f"h{self.n}.db"
        with closing(sqlite3.connect(path)) as db:
            if encoding: db.execute(f"PRAGMA encoding='{encoding}'")
            for ddl in (history.SCHEMA, history.PHASES_SCHEMA, history.CHECKS_SCHEMA): db.execute(ddl)
            _add_cols(db, "runs", [m for m in history.MIGRATIONS if (live_col or m[0] != "live_at")
                                   and (optional or m[0] != "merge_observed_at")])
            if reviews:
                db.execute(history.REVIEWS_SCHEMA)
                _add_cols(db, "reviews", history.REVIEW_MIGRATIONS)
            if landing: db.execute(landing_history.SCHEMA)
            yield db, path
            db.commit()

    def read(self, path, line, since, now, *, row_factory=None):
        def guard(action, table, *_rest):
            return sqlite3.SQLITE_DENY if (action in WRITES or (action == sqlite3.SQLITE_READ and table in ("checks", "phases"))) else sqlite3.SQLITE_OK

        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = row_factory
            db.set_authorizer(guard)
            return delivery_intervals.samples(db, line, since, now)

    def add_run(self, db, rid, *, repo="acme", started=100, finished=None, merged=None, live=None):
        cols = {r[1] for r in db.execute("PRAGMA table_info(runs)")}
        keep = [(k, v) for k, v in (("run_id", rid), ("repo", repo), ("started_at", started),
                                    ("finished_at", finished), ("merge_observed_at", merged), ("live_at", live)) if k in cols]
        db.execute(f"INSERT INTO runs ({','.join(k for k, _ in keep)}) VALUES ({','.join('?' * len(keep))})", [v for _, v in keep])

    def add_rev(self, db, rid, rev, *, approved=None, head=None, verdict="PASS"):
        db.execute("INSERT INTO reviews (run_id, review_id, verdict, approved_at, reviewed_head_sha) VALUES (?,?,?,?,?)",
                   (rid, rev, verdict, approved, head))

    def add_dec(self, db, line, rid, members, batch, s, f, *, dec="check", out="pass", head=H3):
        raw = json.dumps(members) if isinstance(members, list) else members
        db.execute("INSERT INTO landing_decisions (line, run_id, head_sha, members, batch_size, decision, started_at, finished_at, outcome) "
                   "VALUES (?,?,?,?,?,?,?,?,?)", (line, rid, head, raw, batch, dec, s, f, out))

    def test_line_context_suffix_shared_check_and_window(self):
        with self.db_fixture() as (db, path):
            for rid in ("ctx", "r1", "r2", "lo", "hi", "other", "noncov"): self.add_run(db, rid, repo="acme", started=90)
            db.execute("INSERT INTO checks (run_id, kind, started_at, finished_at) VALUES ('r1','landing',120,140)")
            db.execute("INSERT INTO phases (run_id, phase, started_at, ended_at) VALUES ('r1','review',95,105)")
            self.add_rev(db, "r1", "rev1", approved=110, head=H1)
            self.add_rev(db, "r2", "rev1", approved=115, head=H2)
            self.add_dec(db, LINE_A, "r2", ["ctx", "r1", "r2"], 2, 120, 140)
            self.add_dec(db, LINE_B, "other", ["other"], 1, 120, 140)
            for dec, out, s, f in (("hold", None, 120, 140), ("probe", "pass", 120, 140), ("narrow", "pass", 120, 140),
                                   ("check", "fail", 120, 140), ("check", "short", 120, 140), ("check", None, 120, 140),
                                   ("check", "pass", 80, 99), ("check", "pass", 190, 201)):
                self.add_dec(db, LINE_A, "noncov", ["noncov"], 1, s, f, dec=dec, out=out)
            self.add_dec(db, LINE_A, "lo", ["lo"], 1, 95, 100, out="over")
            self.add_dec(db, LINE_A, "hi", ["hi"], 1, 190, 200)
        self.assertEqual(self.read(path, LINE_A, 100, 200, row_factory=sqlite3.Row),
                         [sample("lo", 95.0, 100.0), sample("r1", 120.0, 140.0, 110.0, 110.0),
                          sample("r2", 120.0, 140.0, 115.0, 115.0), sample("hi", 190.0, 200.0)])

    def test_retries_different_heads_and_two_checked_revisions(self):
        with self.db_fixture() as (db, path):
            self.add_run(db, "r1", started=100, merged=205, live=220)
            for rev, at, head, verdict in (("rev1", 110, H1, "FAIL"), ("rev2", None, H1, "FAIL"),
                                           ("rev3", 120, H2, "PASS"), ("rev4", 160, H4, "FAIL"), ("rev5", 210, H5, "PASS")):
                self.add_rev(db, "r1", rev, approved=at, head=head, verdict=verdict)
            self.add_dec(db, LINE_A, "r1", ["r1"], 1, 120, 140, head=H3)
            self.add_dec(db, LINE_A, "r1", ["r1"], 1, 180, 200, out="over", head=H5)
        self.assertEqual(self.read(path, LINE_A, 100, 300), [sample("r1", 180.0, 200.0, 110.0, 160.0, 205.0, 220.0)])
        self.assertEqual(self.read(path, LINE_A, 100, 150), [sample("r1", 120.0, 140.0, 110.0, 110.0)])

    def test_delayed_live_and_outstanding_delivery(self):
        with self.db_fixture() as (db, path):
            for rid, fin, merged, live in (("delayed", 145, 145, 900), ("live_only", 145, None, 850),
                                           ("pending", 145, 145, None), ("unmerged", None, None, None)):
                self.add_run(db, rid, started=100, finished=fin, merged=merged, live=live)
            self.add_dec(db, LINE_A, "unmerged", ["delayed", "live_only", "pending", "unmerged"], 4, 120, 140)
        got = {r["run_id"]: (r["merge_observed_at"], r["live_at"]) for r in self.read(path, LINE_A, 100, 1000)}
        self.assertEqual(got, {"delayed": (145.0, 900.0), "live_only": (None, 850.0), "pending": (145.0, None), "unmerged": (None, None)})

    def test_malformed_rows_ids_utf8_and_starts_isolated(self):
        with self.db_fixture() as (db, path):
            for rid, s, m, l in (("good", 100, 150, 160), ("bad_facts", 100, 130, 180), ("bad_order", 100, 160, 150),
                                 ("future", 100, 500, 600), ("not_started", 210, 215, 220),
                                 ("ms_start", 1_800_000_000 * 1000, None, None), ("huge_start", 1e100, None, None)):
                self.add_run(db, rid, started=s, merged=m, live=l)
            for rid in ("good", "bad_facts", "bad_order", "future"): self.add_dec(db, LINE_A, rid, [rid], 1, 120, 140)
            self.add_dec(db, LINE_A, "good", ["good", "not_started", "ms_start", "huge_start"], 4, 120, 140)
            for rev, at, head in (("ok", 110, H1), ("none", 112, None), ("empty", 112, ""), ("zero", 112, "0" * 40),
                                  ("word", 112, "HEAD"), ("early", 90, H2), ("at_start", 120, H2), ("late", 125, H2),
                                  ("str", "bad", H2), ("inf", float("inf"), H2)):
                self.add_rev(db, "bad_facts", rev, approved=at, head=head)
            for bad in ("..", "nested/run", "bad\0id", "\ud800"):
                for batch in (1, 2): self.add_dec(db, LINE_A, "mal", [bad, "mal"], batch, 120, 140)
            for args in (("bad", "{bad", 1, 120, 140), ("bad", "{}", 1, 120, 140), ("bad", [], 1, 120, 140),
                         ("bad", ["bad", "bad"], 2, 120, 140), ("bad", ["", "bad"], 1, 120, 140),
                         ("bad", [1, "bad"], 1, 120, 140), ("bad", ["bad"], 0, 120, 140), ("bad", ["bad"], 2, 120, 140),
                         ("bad", ["bad"], 1.5, 120, 140), ("ctx", ["ctx", "bad"], 1, 120, 140),
                         ("bad", ["bad"], 1, 150, 140), ("bad", ["bad"], 1, 0, 140), ("bad", ["bad"], 1, float("-inf"), 140)):
                self.add_dec(db, LINE_A, *args)
        for cutoff in (200, 220): self.assertNotIn("not_started", {r["run_id"] for r in self.read(path, LINE_A, 100, cutoff)})
        self.assertEqual({r["run_id"]: r for r in self.read(path, LINE_A, 100, 200)}, {
            "good": sample("good", 120.0, 140.0, None, None, 150.0, 160.0),
            "bad_facts": sample("bad_facts", 120.0, 140.0, 110.0, 110.0, None, 180.0),
            "bad_order": sample("bad_order", 120.0, 140.0, None, None, 160.0, None),
            "future": sample("future", 120.0, 140.0),
            "ms_start": sample("ms_start", 120.0, 140.0), "huge_start": sample("huge_start", 120.0, 140.0)})
        for tbl, col in (("landing_decisions", "run_id"), ("landing_decisions", "members"), ("landing_decisions", "batch_size"),
                         ("runs", "started_at"), ("runs", "merge_observed_at"), ("runs", "live_at"),
                         ("reviews", "approved_at"), ("reviews", "reviewed_head_sha")):
            with self.db_fixture() as (db, bad_utf8):
                for rid in ("good", "bad"):
                    self.add_run(db, rid, started=100, merged=150, live=160)
                    self.add_rev(db, rid, "rev", approved=110, head=H1)
                    self.add_dec(db, LINE_A, rid, [rid], 1, 120, 140)
                db.execute(f"UPDATE {tbl} SET {col}=CAST(X'80' AS TEXT) WHERE run_id='bad'")
            res = {r["run_id"]: r for r in self.read(bad_utf8, LINE_A, 100, 200)}
            self.assertEqual(res["good"], sample("good", 120.0, 140.0, 110.0, 110.0, 150.0, 160.0))
            self.assertEqual("bad" in res, tbl != "landing_decisions")
        self.assertEqual(self.read(path, LINE_A, 200, 100), [])
        self.assertEqual(self.read(path, "", 100, 200), [])
        self.assertEqual(self.read(path, "\ud800", 100, 200), [])

    def test_absent_fields_legacy_and_utf16_databases(self):
        with self.db_fixture(optional=False) as (db, current):
            self.add_run(db, "r1", started=100, finished=145, live=180)
            self.add_dec(db, LINE_A, "ghost", ["r1", "ghost"], 2, 120, 140)
        self.assertEqual(self.read(current, LINE_A, 100, 200),
                         [sample("ghost", 120.0, 140.0), sample("r1", 120.0, 140.0, live=180.0)])
        with self.db_fixture(optional=False, landing=False) as (_, no_landing): pass
        self.assertEqual(self.read(no_landing, LINE_A, 100, 200), [])
        with self.db_fixture(optional=False, reviews=False, live_col=False) as (db, minimal):
            self.add_run(db, "old", started=100, finished=145)
            self.add_dec(db, LINE_A, "old", ["old"], 1, 120, 140)
        self.assertEqual(self.read(minimal, LINE_A, 100, 200), [sample("old", 120.0, 140.0)])
        for enc in ("UTF-16le", "UTF-16be"):
            with self.db_fixture(encoding=enc) as (db, utf16_db):
                self.add_run(db, "run", started=100, merged=150, live=160)
                self.add_rev(db, "run", "rev", approved=110, head=H1)
                self.add_dec(db, LINE_A, "run", ["run"], 1, 120, 140)
            self.assertEqual(self.read(utf16_db, LINE_A, 100, 200), [sample("run", 120.0, 140.0, 110.0, 110.0, 150.0, 160.0)])


if __name__ == "__main__":
    unittest.main()
