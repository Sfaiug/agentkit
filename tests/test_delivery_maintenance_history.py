"""Only a successful full landing can attach optional test maintenance evidence."""

from array import array
from contextlib import closing
from enum import StrEnum
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch
from weakref import proxy

from fixtures.sandbox import Sandbox
from agentkit import history, landing_history, record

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
                  outcome="pass", marks=(0,), maintenance=SAMPLE, body=None,
                  identity=None, shadow=None, line="main"):
        state = {"waiting_on": {"line": line}}
        identity = dict(identity or {"tree_sha": "tree-1", "head_sha": "head-1"})
        kwargs = {k: v for k, v in (("collect", collect), ("shadow", shadow)) if v is not None and v is not False}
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

    def test_verification_shadow_single_writer_lazy_no_backfill_and_before_yield(self):
        base, tree, head = "1" * 40, "2" * 40, "3" * 40
        ident = {"tree_sha": tree, "head_sha": head}
        self.run_check(at=1, identity=ident)
        for decision in ("narrow", "probe", "hold"):
            self.run_check(at=5, decision=decision, identity=ident, shadow=(base, tree, ("echo ok",)))
        self.assertNotIn("verification_shadow", self.cols())
        seen, real_write = [], history._write
        writes = []
        def counted(fn, *a, **kw):
            writes.append(1)
            return real_write(fn, *a, **kw)
        def inspect(*_):
            seen.append((len(writes), self.rows(
                "SELECT outcome, finished_at, verification_shadow FROM landing_decisions ORDER BY rowid")[-1]))
        with (patch.object(history, "_write", side_effect=counted),
              patch.object(landing_history, "_checks_mark") as mark):
            self.run_check(at=10, identity=ident, shadow=(base, tree, ("cmd1", "cmd2")), body=inspect)
            mark.assert_not_called()
        digest = hashlib.sha256(json.dumps(["cmd1", "cmd2"], separators=(",", ":")).encode()).hexdigest()
        expected = json.dumps({"v": 1, "base": base, "tree": tree, "commands": digest}, separators=(",", ":"))
        self.assertEqual(seen, [(1, (None, None, expected))])
        # Valid edge cases: base == tree, empty checks, and 64-hex SHA-256 identities.
        self.run_check(at=40, identity=ident, shadow=(tree, tree, ()))
        b64, t64, h64 = "a" * 64, "b" * 64, "c" * 64
        self.run_check(at=70, identity={"tree_sha": t64, "head_sha": h64}, shadow=(b64, t64, ("run",)))
        rows = self.rows("SELECT decision, outcome, verification_shadow FROM landing_decisions ORDER BY rowid")
        self.assertEqual([r[2] for r in rows[:4]], [None] * 4)
        empty_d = hashlib.sha256(b"[]").hexdigest()
        run_d = hashlib.sha256(b'["run"]').hexdigest()
        self.assertEqual(rows[4:], [
            ("check", "pass", expected),
            ("check", "pass", json.dumps({"v": 1, "base": tree, "tree": tree, "commands": empty_d}, separators=(",", ":"))),
            ("check", "pass", json.dumps({"v": 1, "base": b64, "tree": t64, "commands": run_d}, separators=(",", ":")))])

    def test_verification_shadow_suppresses_invalid_inputs_and_mismatched_identities(self):
        base, tree, head = "1" * 40, "2" * 40, "3" * 40
        good = {"tree_sha": tree, "head_sha": head}
        Boom = type("Boom", (), {"__iter__": lambda _s: (_ for _ in ()).throw(RuntimeError("bad"))})
        cases = [
            *((good, (b, tree, ("ok",)), "main") for b in (None, "short", "A" * 40, "0" * 40, "1" * 64)),
            (good, (base, "4" * 40, ("ok",)), "main"),
            ({"tree_sha": None, "head_sha": head}, (base, None, ("ok",)), "main"),
            *(({"tree_sha": tree, "head_sha": h}, (base, tree, ("ok",)), "main") for h in (None, tree, base)),
            *((good, (base, tree, ("ok",)), ln) for ln in ("", "main\0x")),
            *((good, sh, "main") for sh in ("not-a-tuple", (base, tree))),
            *((good, (base, tree, c), "main") for c in (
                None, "echo ok", b"echo ok", {"echo ok": 1}, {"echo ok"}, ["echo ok"],
                (123,), ("   ",), ("ok\0bad",), ("\ud800",), Boom(), (x for x in ("ok",)))),
        ]
        for idx, (ident, shadow, line) in enumerate(cases):
            self.run_check(at=10 + idx, identity=ident, shadow=shadow, line=line)
        self.assertNotIn("verification_shadow", self.cols())
        self.assertEqual(self.rows("SELECT outcome FROM landing_decisions"), [("pass",)] * len(cases))

    def test_alert_needs_its_original_seal_bounds_and_usable_evidence(self):
        base, tree, head = "1" * 40, "2" * 40, "3" * 40
        evidence = ([{"tests": ["a", "b"]}, {"tests": ["b"]}], ["c", "c"], [[1, 0, 0], [1, 1]])

        def check(data=evidence, change=None):
            def reported(attempt, *_):
                attempt.evidence = data
                self.add_check()
                if change:
                    with self.db() as db, db:
                        db.execute(f"UPDATE landing_decisions SET {change} "
                                   "WHERE rowid=(SELECT MAX(rowid) FROM landing_decisions)")
            self.run_check(identity={"tree_sha": tree, "head_sha": head}, shadow=(base, tree, ("cmd",)),
                           collect=True, outcome="fail", marks=(1,), body=reported)

        for change in ("verification_shadow=NULL", "verification_shadow=verification_shadow||' '",
                       "after_check=after_check+1"):
            check(change=change)
        for bad in (([{"failed": ["raw"]}], [], [[1]]), ([], ["\ud800"], [[1]]),
                    ([], ["é" * 2049], [[1]]), ([], ["x"] * 1025, [[1]]),
                    ([], list(map(str, range(1000))), [[1]]), ([], [], [[None, 1]]),
                    ([], [], [[1] * 100]), ([], [], [[True]])):
            check(bad)
        with (patch.object(landing_history, "_record_verification_alert", side_effect=record.StopRequested),
              self.assertRaises(record.StopRequested)):
            check()
        self.assertNotIn("verification_alert", self.cols())
        self.assertEqual(set(self.rows("SELECT outcome, finished_at FROM landing_decisions")), {("fail", 30.0)})
        check()
        check(change="verification_alert='kept'")
        (raw,), (kept,) = self.rows("SELECT verification_alert FROM landing_decisions "
                                   "WHERE verification_alert IS NOT NULL ORDER BY rowid")
        self.assertEqual(kept, "kept")
        a, b, c = (hashlib.sha256(name).hexdigest() for name in (b"a", b"b", b"c"))
        self.assertEqual(raw, json.dumps({"v": 1, "labels": sorted([a, b]), "flaky": [c],
                                          "attempts": [3, 2]}, separators=(",", ":")))

    def test_alert_matches_the_written_window_even_as_other_checks_arrive(self):
        base, tree, head = "1" * 40, "2" * 40, "3" * 40

        def reported(attempt, *_):
            self.add_check()
            attempt.evidence = ([], ["test_api"], [[0]])

        for event, bound in (("INSERT", None), ("INSERT", "after_check"),
                             ("UPDATE OF finished_at", None), ("UPDATE OF finished_at", "through_check")):
            change = (f"UPDATE landing_decisions SET {bound}=last_insert_rowid() WHERE rowid=NEW.rowid;"
                      if bound else "")
            with self.db() as db:
                db.execute(landing_history.SCHEMA)
                db.execute(f"CREATE TRIGGER concurrent AFTER {event} ON landing_decisions BEGIN "
                           "INSERT INTO checks (run_id, kind) VALUES ('fix-docs', 'landing'); "
                           f"{change} END")
            self.run_check(identity={"tree_sha": tree, "head_sha": head}, shadow=(base, tree, ("cmd",)),
                           collect=True, maintenance=None, body=reported)
            with self.db() as db:
                db.execute("DROP TRIGGER concurrent")
        self.assertEqual(self.rows("SELECT outcome, verification_alert IS NOT NULL "
                                   "FROM landing_decisions ORDER BY rowid"),
                         [("pass", 1), ("pass", 0), ("pass", 1), ("pass", 0)])

    def test_verification_shadow_nonwaiting_full_tampered_and_stop_propagation(self):
        base, tree, head = "1" * 40, "2" * 40, "3" * 40
        ident, shadow = {"tree_sha": tree, "head_sha": head}, (base, tree, ("echo ok",))
        real_shadow = landing_history._record_verification_shadow
        busy, full_errs = [], []
        # Nonwaiting transaction fails immediately on lock without losing start row or migrating schema.
        def locked(db, *args):
            with self.db() as other:
                other.execute("BEGIN IMMEDIATE")
                try: real_shadow(db, *args)
                except sqlite3.OperationalError as exc:
                    busy.append(exc.sqlite_errorcode & 255)
                    raise
                finally: other.rollback()
        with patch.object(landing_history, "_record_verification_shadow", side_effect=locked):
            self.run_check(at=10, identity=ident, shadow=shadow)
        # Full database and runtime errors lose only the observation and keep old schema.
        def full(db, *args):
            db.execute(f"PRAGMA max_page_count={db.execute('PRAGMA page_count').fetchone()[0]}")
            try: real_shadow(db, *args)
            except sqlite3.Error as exc: full_errs.append(exc.sqlite_errorcode); raise
        with patch.object(landing_history, "_record_verification_shadow", side_effect=full):
            self.run_check(at=20, batch=(["x" * 3900], 1), identity=ident, shadow=shadow)
        with patch.object(landing_history, "_record_verification_shadow", side_effect=RuntimeError("boom")):
            self.run_check(at=30, identity=ident, shadow=shadow)
        # Stops propagate while leaving the already-committed start row intact and schema unchanged.
        ran = []
        for idx, exc in enumerate((KeyboardInterrupt("stop"), record.StopRequested("stop"))):
            with (patch.object(landing_history, "_record_verification_shadow", side_effect=exc),
                  self.assertRaises(type(exc))):
                self.run_check(at=40 + idx, identity=ident, shadow=shadow,
                               body=lambda *_: ran.append(1))
        self.assertEqual((busy, full_errs, ran, "verification_shadow" in self.cols()),
                         ([sqlite3.SQLITE_BUSY], [sqlite3.SQLITE_FULL], [], False))
        self.assertEqual(
            self.rows("SELECT decision, outcome, finished_at FROM landing_decisions ORDER BY rowid"),
            [("check", "pass", 30.0), ("check", "pass", 40.0), ("check", "pass", 50.0),
             ("check", None, None), ("check", None, None)])
        # Now allow one real shadow write, then verify tampered, finished or already-observed rows are skipped.
        self.run_check(at=60, identity=ident, shadow=shadow)
        mutations = ("line='other'", "run_id='other'", "tree_sha='other'", "head_sha='other'",
                     "members='[\"other\"]'", "batch_size=9", "decision='narrow'", "started_at=999",
                     "finished_at=999", "outcome='pass'", "after_check=NULL", "through_check=1",
                     "verification_shadow='{\"kept\":1}'")
        for idx, stmt in enumerate(mutations):
            def tampered(db, row, *args, _stmt=stmt):
                db.execute(f"UPDATE landing_decisions SET {_stmt} WHERE rowid=?", (row,))
                real_shadow(db, row, *args)
            with patch.object(landing_history, "_record_verification_shadow", side_effect=tampered):
                self.run_check(at=100 + idx, identity=ident, shadow=shadow)
        self.assertEqual(self.rows("SELECT verification_shadow FROM landing_decisions ORDER BY rowid")[-len(mutations):],
                         [(None,)] * (len(mutations) - 1) + [('{"kept":1}',)])


if __name__ == "__main__":
    unittest.main()
