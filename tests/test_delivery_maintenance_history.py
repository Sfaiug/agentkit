"""Only a successful full landing can attach optional test maintenance evidence."""

from array import array
from contextlib import closing
from enum import StrEnum
import json
import sqlite3
import unittest
from unittest.mock import patch
from weakref import proxy

from fixtures.sandbox import Sandbox
from agentkit import history, landing_history

ONE, TWO = (["fix-api"], 1), (["fix-api", "fix-web"], 2)
SAMPLE = {"repository_id": "abc123ffe456", "suite": "sha256-suite", "total": 900,
          "pieces": 4, "files": [["test/a", "blob-a", 110.2]]}
_Report = type("_Report", (dict,), {})
_NoBoolMarks = type("_NoBoolMarks", (list,), {"__bool__": lambda _s: (_ for _ in ()).throw(ValueError("no bool"))})


class _RetriedMarks:
    def __init__(self): self._snaps = iter(([0, 1], [0, 0]))
    def __iter__(self): return iter(next(self._snaps, [0, 0]))


class _StrictOutcome(StrEnum):
    PASS = "pass"
    def __eq__(self, other):
        if not isinstance(other, _StrictOutcome): raise TypeError("compare by enum")
        return self is other


class MaintenanceHistory(Sandbox):
    def setUp(self):
        super().setUp()
        history.start_run("fix-api", repo="acme")

    def db(self): return closing(sqlite3.connect(history.path()))

    def add_check(self, rowid=None):
        with self.db() as db, db:
            db.execute("INSERT INTO checks (rowid, run_id, kind) VALUES (?, 'fix-api', 'landing')", (rowid,))

    def cols(self):
        with self.db() as db: return [c[1] for c in db.execute("PRAGMA table_info(landing_decisions)")]

    def rows(self, sql="SELECT decision, outcome, after_check, through_check, maintenance "
                       "FROM landing_decisions ORDER BY rowid"):
        with self.db() as db: return db.execute(sql).fetchall()

    def run_check(self, *, at=10, step=20, decision="check", batch=ONE, collect=False,
                  outcome="pass", marks=(0,), maintenance=SAMPLE, body=None):
        state, identity = {"waiting_on": {"line": "main"}}, {"tree_sha": "tree-1", "head_sha": "head-1"}
        kwargs = {"collect": collect} if collect else {}
        with patch.object(landing_history.time, "time", return_value=at) as clock:
            with landing_history.check(self.root / "fix-api", state, identity, decision, batch, **kwargs) as a:
                a.outcome, a.marks, a.maintenance = outcome, list(marks) if type(marks) is tuple else marks, maintenance
                if body is not None: body(a, identity, state)
                clock.return_value += step

    def test_ordinary_opt_out_and_non_check_do_no_extra_reads_or_migration(self):
        with self.assertRaises(TypeError):
            landing_history.check(self.root / "fix-api", {"waiting_on": {"line": "main"}},
                                  {"tree_sha": "tree-1", "head_sha": "head-1"}, "check", ONE, True).__enter__()
        with patch.object(landing_history, "_checks_mark") as mark:
            self.run_check(collect=False, maintenance=SAMPLE)
            for decision in ("narrow", "probe", "hold"):
                self.run_check(decision=decision, collect=True, maintenance=SAMPLE)
            mark.assert_not_called()
        self.assertEqual(("maintenance" in self.cols(),
                          self.rows("SELECT decision, outcome, started_at, finished_at FROM landing_decisions ORDER BY rowid")),
                         (False, [(d, "pass", 10.0, 30.0) for d in ("check", "narrow", "probe", "hold")]))

    def test_opt_in_with_no_report_keeps_verdict_under_small_allocation_limit(self):
        self.run_check(at=1, collect=False, maintenance=None)
        connect, real_mark, reads = history._connect, landing_history._checks_mark, []
        def tight(*a, **kw):
            db = connect(*a, **kw)
            if not kw.get("readonly"): db.execute(f"PRAGMA max_page_count={db.execute('PRAGMA page_count').fetchone()[0]}")
            return db
        with (patch.object(landing_history, "_checks_mark", side_effect=lambda: (reads.append(1), real_mark())[1]),
              patch.object(history, "_connect", side_effect=tight)):
            self.run_check(at=10, collect=True, maintenance=None)
        self.assertEqual((len(reads), "maintenance" in self.cols(),
                          self.rows("SELECT outcome, finished_at FROM landing_decisions ORDER BY rowid")[-1]),
                         (1, False, ("pass", 30.0)))

    def test_old_schema_lazy_migration_preserves_legacy_rows_estimates_indexes_and_head(self):
        with self.db() as db, db:
            db.execute(landing_history.SCHEMA)
            db.executemany("INSERT INTO landing_decisions (line, run_id, decision, members, batch_size, "
                           "started_at, finished_at, outcome) VALUES ('main', 'fix-api', ?, '[\"old\"]', 1, ?, ?, ?)",
                           [("check", 1, 21, "pass"), ("hold", 22, 22, None), ("check", 23, 43, "pass")])
        with patch.object(landing_history.time, "time", return_value=50):
            landing_history.hold("main", "fix-api", "tree-old", ONE)
        before_est, = self.rows("SELECT batch_estimate FROM landing_decisions WHERE rowid=4")[0]
        self.assertTrue(before_est and "maintenance" not in self.cols())
        self.add_check()
        def mutate(_a, identity, state):
            identity["head_sha"], state["waiting_on"]["line"] = "mutated-head", "mutated-line"
            self.add_check(); self.add_check()
        self.run_check(at=60, batch=TWO, collect=True, marks=array("i", [0, 0]), body=mutate)
        self.run_check(at=90, collect=True, marks=_NoBoolMarks([0, 0]))
        self.run_check(at=120, collect=True, marks=(x for x in (0, 0)))
        with self.db() as db:
            indexes = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='landing_decisions'")}
        self.assertTrue("maintenance" in self.cols() and "ak_landing_batch_replay" in indexes)
        all_rows = self.rows("SELECT decision, head_sha, after_check, through_check, batch_estimate, maintenance FROM landing_decisions ORDER BY rowid")
        self.assertEqual(([r[-1] for r in all_rows[:4]], all_rows[3][4], all_rows[4][:5], *(json.loads(r[5]) for r in all_rows[4:7])),
                         ([None, None, None, None], before_est, ("check", "head-1", 1, 3, None), SAMPLE, SAMPLE, SAMPLE))

    def test_older_sqlite_mode_attaches_valid_report_and_rejects_inverted_bounds(self):
        sql_seen, connect = [], history._connect
        def traced(*a, **kw):
            db = connect(*a, **kw); db.set_trace_callback(sql_seen.append); return db
        def wipe(*_):
            with self.db() as db, db: db.execute("DELETE FROM checks")
        with (patch.object(sqlite3, "sqlite_version_info", (3, 34, 0)),
              patch.object(history, "_connect", side_effect=traced)):
            self.run_check(at=10, collect=True, body=lambda *_: self.add_check(100))
            self.run_check(at=40, collect=True, body=wipe)
        self.assertFalse(any("RETURNING" in s.upper() for s in sql_seen))
        rows = self.rows()
        self.assertEqual((rows[0][:4], json.loads(rows[0][4]), rows[1]),
                         (("check", "pass", 0, 100), SAMPLE, ("check", "pass", 100, 0, None)))

    def test_failed_short_interrupted_and_encoding_interruption_handling(self):
        self.run_check(at=10, collect=True, outcome="fail", marks=(1,))
        self.run_check(at=40, collect=True, outcome="short", marks=(0,))
        self.run_check(at=50, collect=True, outcome=_StrictOutcome.PASS, marks=(0,))
        for at, exc in ((70, RuntimeError("boom")), (100, KeyboardInterrupt("stop"))):
            with self.assertRaises(type(exc)):
                self.run_check(at=at, collect=True, body=lambda *_, e=exc: (_ for _ in ()).throw(e))
        InterruptMarks = type("InterruptMarks", (), {
            "__iter__": lambda _s: iter((0, 0)),
            "__class__": property(lambda _s: (_ for _ in ()).throw(KeyboardInterrupt("marks")))})
        InterruptDict = type("InterruptDict", (dict,),
                             {"items": lambda _s: (_ for _ in ()).throw(KeyboardInterrupt("enc"))})
        for at, kw in ((130, {"maintenance": InterruptDict(SAMPLE)}), (160, {"marks": InterruptMarks()})):
            with self.assertRaises(KeyboardInterrupt): self.run_check(at=at, collect=True, **kw)
        self.assertEqual(("maintenance" in self.cols(),
                          self.rows("SELECT outcome, finished_at FROM landing_decisions ORDER BY rowid")),
                         (False, [("fail", 30.0), ("short", 60.0), ("pass", 70.0),
                                  ("pass", 70.0), ("pass", 100.0), ("pass", 150.0), ("pass", 180.0)]))

    def test_bad_marks_and_bad_records_keep_verdict_without_second_read_or_migration(self):
        reads, real_mark, circular = [], landing_history._checks_mark, {}
        circular["self"] = circular
        bad_marks = ([], [0, 1], [False], [0.0], [0, None], {0: 1}, {0}, b"\x00", _RetriedMarks())
        bad_records = (None, [], "{}", 123, True, proxy(_Report(SAMPLE)), {"x": float("nan")},
                       {"x": float("inf")}, {"x": float("-inf")}, {"x": object()}, circular)
        with patch.object(landing_history, "_checks_mark", side_effect=lambda: (reads.append(1), real_mark())[1]):
            for idx, marks in enumerate(bad_marks): self.run_check(at=10 + idx, collect=True, marks=marks)
            for idx, rec in enumerate(bad_records): self.run_check(at=100 + idx, collect=True, maintenance=rec)
        self.assertEqual((len(reads), "maintenance" in self.cols()), (len(bad_marks) + len(bad_records), False))
        self.assertEqual([r[0] for r in self.rows("SELECT outcome FROM landing_decisions ORDER BY rowid")],
                         ["pass", "pass", "pass", "pass", None, "pass", "pass", "pass", "pass"]
                         + ["pass"] * len(bad_records))

    def test_changed_bounds_missing_boundaries_and_replaced_rows_skip_maintenance(self):
        real_mark, connect = landing_history._checks_mark, history._connect
        for bump_on in (1, 2):
            seen = [0]
            def bumped(_bump=bump_on, _seen=seen):
                _seen[0] += 1
                if _seen[0] == _bump: self.add_check()
                return real_mark()
            with patch.object(landing_history, "_checks_mark", side_effect=bumped):
                self.run_check(at=10 * bump_on, collect=True)
        with patch.object(history, "_connect", side_effect=lambda *a, **kw: (
                (_ for _ in ()).throw(sqlite3.OperationalError("locked")) if kw.get("readonly") else connect(*a, **kw))):
            self.run_check(at=30, collect=True)
        with patch.object(landing_history, "_checks_mark", side_effect=[real_mark(), None]):
            self.run_check(at=40, collect=True)
        def delete_row(*_):
            with self.db() as db, db: db.execute("DELETE FROM landing_decisions WHERE rowid=(SELECT MAX(rowid) FROM landing_decisions)")
        with patch.object(landing_history, "_checks_mark", side_effect=[real_mark()]) as mark:
            self.run_check(at=50, collect=True, body=delete_row)
        self.assertEqual((mark.call_count, "maintenance" in self.cols()), (1, False))
        self.run_check(at=60, collect=True)
        real_record = landing_history._record_maintenance
        mutations = ("line='other'", "run_id='other'", "tree_sha='other'", "head_sha='other'",
                     "members='[\"other\"]'", "batch_size=9", "decision='narrow'", "started_at=999",
                     "finished_at=999", "outcome='fail'", "after_check=999", "through_check=999",
                     "after_check=NULL", "through_check=NULL", "maintenance='{\"kept\":1}'")
        for idx, stmt in enumerate(mutations):
            def tampered(db, *args, _stmt=stmt):
                db.execute(f"UPDATE landing_decisions SET {_stmt} WHERE rowid=?", (args[1],))
                real_record(db, *args)
            with patch.object(landing_history, "_record_maintenance", side_effect=tampered):
                self.run_check(at=100 + idx, collect=True)
        self.assertEqual(self.rows("SELECT maintenance FROM landing_decisions ORDER BY rowid")[-len(mutations):],
                         [(None,)] * (len(mutations) - 1) + [('{"kept":1}',)])

    def test_failed_and_raced_first_optional_writes_retain_verdict_and_old_schema(self):
        real_record, connect, errors, busy = landing_history._record_maintenance, history._connect, [], []
        def full(db, *args):
            db.execute(f"PRAGMA max_page_count={db.execute('PRAGMA page_count').fetchone()[0]}")
            try: real_record(db, *args)
            except sqlite3.Error as exc: errors.append(exc.sqlite_errorcode); raise
        with patch.object(landing_history, "_record_maintenance", side_effect=full):
            self.run_check(at=10, collect=True, maintenance={"big": "x" * 1000000})
        with patch.object(landing_history, "_record_maintenance", side_effect=RuntimeError("boom")):
            self.run_check(at=40, collect=True)
        self.assertEqual((errors, "maintenance" in self.cols()), ([sqlite3.SQLITE_FULL], False))
        def traced(*a, **kw):
            db = connect(*a, **kw)
            def race(sql):
                if not busy and sql.startswith("ALTER TABLE landing_decisions"):
                    with self.assertRaises(sqlite3.OperationalError) as exc:
                        with closing(sqlite3.connect(history.path(), timeout=0.05)) as ed, ed:
                            ed.execute("UPDATE landing_decisions SET through_check=99")
                    busy.append(exc.exception.sqlite_errorcode & 255)
            if not kw.get("readonly"): db.set_trace_callback(race)
            return db
        with patch.object(history, "_connect", side_effect=traced):
            self.run_check(at=70, collect=True)
        self.assertEqual(busy, [sqlite3.SQLITE_BUSY])
        self.assertEqual(
            self.rows("SELECT decision, outcome, started_at, finished_at, maintenance FROM landing_decisions ORDER BY rowid"),
            [("check", "pass", 10.0, 30.0, None), ("check", "pass", 40.0, 60.0, None),
             ("check", "pass", 70.0, 90.0, json.dumps(SAMPLE))])


if __name__ == "__main__":
    unittest.main()
