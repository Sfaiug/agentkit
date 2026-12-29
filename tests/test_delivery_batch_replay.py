"""Landing decisions keep only what the line could tell them when they began."""

from contextlib import closing
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import (batch_replay, gitcall, history, landing_history, record,
                      verification_repair, verification_result)

ONE = (["fix-api"], 1)
TWO = (["fix-api", "fix-web"], 2)


class BatchReplay(Sandbox):
    def setUp(self):
        super().setUp()
        history.start_run("fix-api", repo="acme")

    def hold(self, at, batch=ONE):
        with patch.object(landing_history.time, "time", return_value=at):
            landing_history.hold("main", "fix-api", "tree", batch)

    def check(self, at, batch=ONE):
        state = {"waiting_on": {"line": "main"}}
        identity = {"tree_sha": "tree", "head_sha": "head"}
        with patch.object(landing_history.time, "time", return_value=at) as clock:
            with landing_history.check(self.root / "fix-api", state, identity, "check", batch) as result:
                result.outcome = "pass"
                clock.return_value += 20

    def rows(self):
        with closing(sqlite3.connect(history.path())) as db:
            return db.execute("SELECT decision, started_at, finished_at, batch_estimate "
                              "FROM landing_decisions ORDER BY rowid").fetchall()

    def joined(self):
        self.check(10)
        self.hold(40)
        self.hold(42, TWO)
        self.check(45, TWO)

    def test_only_new_holds_replay_and_later_evidence_never_changes_them(self):
        self.joined()
        self.assertEqual(self.rows(), [("check", 10, 30, None), ("hold", 40, 40, None),
                                       ("hold", 42, 42, None), ("check", 45, 65, None)])
        self.hold(70)
        frozen = self.rows()[-1][-1]
        self.assertEqual(json.loads(frozen), {
            "sample_size": 1, "typical_check_seconds": 20, "gross_saved_seconds": 10,
            "spread_seconds": None, "median_wait_seconds": 5, "joined": 1, "failed_batches": 0})
        with patch.object(landing_history, "_observe") as observe:
            self.hold(71)
            self.check(74)
            landing_history.hold("main", "unknown", "tree", ONE)
            observe.assert_not_called()
        self.hold(100)
        self.assertEqual(self.rows()[4:6], [("hold", 70, 71, frozen), ("check", 74, 94, None)])
        self.assertEqual(json.loads(self.rows()[-1][-1])["sample_size"], 2)
        self.hold(101, TWO)
        self.assertEqual(json.loads(self.rows()[-1][-1])["median_wait_seconds"], 3)

    def test_old_decisions_supply_evidence_but_are_never_backfilled(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(landing_history.SCHEMA)
            db.executemany(
                "INSERT INTO landing_decisions (line, decision, members, batch_size, "
                "started_at, finished_at, outcome) VALUES ('main', ?, '[\"old\"]', 1, ?, ?, ?)",
                [("check", 10, 30, "pass"), ("hold", 31, 31, None), ("check", 32, 52, "pass")])
        self.hold(60)
        self.assertEqual(self.rows()[:3], [("check", 10, 30, None), ("hold", 31, 31, None),
                                           ("check", 32, 52, None)])
        self.assertEqual(json.loads(self.rows()[-1][-1])["gross_saved_seconds"], -1)

    def test_replay_survives_comments_and_renames_in_the_index_definition(self):
        self.check(10)
        self.hold(40)
        self.check(42)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP INDEX ak_landing_batch_replay")
            db.execute("CREATE INDEX ak_landing_batch_replay ON landing_decisions(line) "
                       "WHERE /* Exclude probes. */ decision IN ('hold', -- and checks\n'check')")
            db.execute("ALTER TABLE landing_decisions RENAME TO saved_decisions")
            db.execute("ALTER TABLE saved_decisions RENAME TO landing_decisions")
            db.execute("ALTER TABLE landing_decisions RENAME COLUMN decision TO saved_decision")
            db.execute("ALTER TABLE landing_decisions RENAME COLUMN saved_decision TO decision")
        self.hold(70)
        self.assertEqual(json.loads(self.rows()[-1][-1])["gross_saved_seconds"], -2)

    def test_a_full_database_loses_only_the_estimate(self):
        self.joined()
        observe, errors = landing_history._observe, []

        def limited(db, *args):
            pages, = db.execute("PRAGMA page_count").fetchone()
            db.execute(f"PRAGMA max_page_count={pages}")
            try:
                observe(db, *args)
            except sqlite3.Error as exc:
                errors.append(exc.sqlite_errorcode)
                raise

        with (patch.object(landing_history, "_observe", limited),
              patch.object(batch_replay, "estimate", return_value={"large": "x" * 1000000})):
            self.hold(70)
        self.assertEqual(errors, [sqlite3.SQLITE_FULL])
        self.hold(71)
        self.check(74)
        self.assertEqual(self.rows()[-2:], [("hold", 70, 71, None), ("check", 74, 94, None)])

    def test_broken_replay_or_index_cannot_stop_a_decision(self):
        self.joined()
        with patch.object(batch_replay, "estimate", side_effect=RuntimeError):
            self.hold(70)
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP INDEX ak_landing_batch_replay")
            db.execute("CREATE INDEX ak_landing_batch_replay ON landing_decisions(started_at)")
        with patch.object(batch_replay, "estimate") as estimate:
            self.hold(71, TWO)
            estimate.assert_not_called()
        self.check(72, TWO)
        self.assertEqual(self.rows()[-3:], [("hold", 70, 70, None), ("hold", 71, 71, None),
                                            ("check", 72, 92, None)])
        with closing(sqlite3.connect(history.path())) as db:
            db.execute("DROP INDEX ak_landing_batch_replay")
        self.hold(100)
        self.assertEqual(json.loads(self.rows()[-1][-1])["sample_size"], 2)

    def test_unreadable_history_loses_only_the_estimate(self):
        self.joined()
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("UPDATE landing_decisions SET members=CAST(x'ff' AS TEXT) WHERE rowid=1")
        self.hold(70)
        self.assertEqual(self.rows()[-1], ("hold", 70, 70, None))

    def test_a_reused_rowid_or_an_existing_estimate_is_left_alone(self):
        self.joined()
        observe = landing_history._observe

        def changed(db, row, stack, now):
            db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=?", (row,))
            observe(db, row, stack, now)

        with patch.object(landing_history, "_observe", changed):
            change = "tree_sha='replacement'"
            self.hold(70)
            change = "batch_estimate='{}'"
            self.hold(71)
        self.assertEqual(self.rows()[-2:], [("hold", 70, 70, None), ("hold", 71, 71, "{}")])

    def test_bounded_line_and_rowid_seek_even_with_single_line_statistics(self):
        self.hold(1)
        for predicate in (None, "decision IN ('hold','check') OR decision='probe'", "line IS NOT NULL"):
            with self.subTest(predicate=predicate):
                self.bounded_replay(predicate)

    def bounded_replay(self, predicate):
        insert = "INSERT INTO landing_decisions (line, decision, started_at) VALUES (?, ?, ?)"
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DELETE FROM landing_decisions")
            if predicate:
                db.execute("DROP INDEX ak_landing_batch_replay")
                db.execute("CREATE INDEX ak_landing_batch_replay ON landing_decisions(line) "
                           f"WHERE {predicate}")
            db.executemany(insert, (("main", "check", n) for n in range(500)))
            db.execute("ANALYZE")
            db.execute(insert, ("main", "hold", 2))
            db.executemany(insert, [("other", "check", 1), ("main", "probe", 1),
                                    ("main", "narrow", 1)] * 5000)

        observe, ticks = landing_history._observe, []

        def delayed(db, *args):
            db.executemany(insert, [("main", "check", 1)] * 5000)
            db.set_progress_handler(lambda: ticks.append(1), 100)
            observe(db, *args)

        with (patch.object(landing_history, "_observe", delayed),
              patch.object(batch_replay, "estimate", return_value=None) as estimate):
            self.hold(600, TWO)
        self.assertLess(len(ticks), 50)
        if predicate:
            estimate.assert_not_called()
            return
        expected = [("check", None, None, n, None, None)
                    for n in range(501 - batch_replay.LIMIT, 500)]
        estimate.assert_called_once_with([*expected, ("hold", None, None, 2, None, None)], 2, 600)


class FocusPrediction(Sandbox):
    HEAD, TREE, BASE = "a" * 40, "b" * 40, "c" * 40

    def setUp(self):
        super().setUp()
        history.start_run("fix-api", repo="acme")
        self.db = self.enterContext(closing(sqlite3.connect(history.path(), isolation_level=None, timeout=0)))
        self.db.row_factory = sqlite3.Row
        self.enterContext(patch.object(landing_history.time, "time", return_value=20))
        self.db.executemany("INSERT INTO checks (run_id, tree, kind, exit, rerun, narrow, "
                            "requested_at, started_at, finished_at) VALUES ('fix-api', ?, ?, 0, 0, 0, ?, ?, ?)",
                            [(self.HEAD, "rules", 8, 9, 10), (self.HEAD, "done-when", 10, 11, 14)])

    def latest(self):
        return dict(self.db.execute("SELECT * FROM landing_decisions ORDER BY rowid DESC LIMIT 1").fetchone())

    def start(self, head=HEAD, batch=ONE, decision="check", scratch=None):
        return landing_history.check(self.root / "fix-api", {"waiting_on": {"line": "main"}},
                                     {"tree_sha": self.TREE, "head_sha": head}, decision, batch,
                                     shadow=(self.BASE, self.TREE, ("suite",)), scratch=scratch)

    def check(self, **kwargs):
        with self.start(**kwargs) as result:
            row = self.latest()
            self.assertIsNone(row["outcome"])
            self.assertIsNotNone(row["verification_shadow"])
            result.outcome = "fail"
            return row.get("verification_focus_s")

    def test_only_the_lone_run_on_this_head_predicts_before_dispatch(self):
        for batch in (TWO, (["fix-web", "fix-api"], 1), (["fix-web"], 1)):
            self.assertIsNone(self.check(batch=batch))
        self.assertIsNone(self.check(decision="behind"))
        self.assertIsNone(self.check(head="d" * 40))
        self.assertNotIn("verification_focus_s", self.latest())
        with self.start() as result:
            self.assertEqual(self.latest()["verification_focus_s"], 6.)
            self.db.execute("UPDATE checks SET exit=1")
            result.outcome = "fail"
        self.assertEqual((self.latest()["verification_focus_s"], self.latest()["outcome"]), (6., "fail"))
        self.assertIsNone(self.check())
        self.db.execute("UPDATE checks SET exit=0, requested_at=20, started_at=20, finished_at=20")
        self.assertEqual(self.check(), 0.)
        self.assertEqual([r[0] for r in self.db.execute(
            "SELECT verification_focus_s FROM landing_decisions ORDER BY rowid")], [None] * 5 + [6., None, 0.])

    def test_every_focused_row_must_be_clean_and_both_kinds_present(self):
        self.db.execute("UPDATE checks SET kind='rules'")
        self.assertIsNone(self.check())
        self.db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=1")
        self.db.execute("UPDATE checks SET kind='done-when' WHERE rowid=2")
        self.assertEqual(self.check(), 8.)
        for change in ("exit=1", "rerun=1", "narrow=1", "exit=NULL", "requested_at=0",
                       "requested_at=10", "started_at=11", "finished_at=NULL", "finished_at=21",
                       "finished_at=1e999", "started_at='invalid'"):
            with self.subTest(change=change):
                self.db.execute(f"UPDATE checks SET {change} WHERE rowid=3")
                self.assertIsNone(self.check())
                self.db.execute("DELETE FROM checks WHERE rowid=3")
                self.db.execute("INSERT INTO checks SELECT * FROM checks WHERE rowid=1")

    def test_bounded_seek_ignores_other_runs_and_never_loads_unrelated_clocks(self):
        self.db.execute("ANALYZE checks")
        self.db.execute("BEGIN")
        self.db.executemany("INSERT INTO checks (run_id) VALUES (?)", ((f"older-{n}",) for n in range(5000)))
        self.db.executemany("INSERT INTO checks (run_id, kind, tree, started_at) VALUES "
                            "('fix-api', ?, ?, zeroblob(2000000))", [("rules", "d" * 40), ("landing", self.HEAD)])
        self.db.commit()
        focus, ticks, locks = landing_history._focus, [], []

        def bounded(db, *args):
            locks.append((db.in_transaction, db.execute("PRAGMA busy_timeout").fetchone()[0]))
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10 ** 6)
            db.set_progress_handler(lambda: ticks.append(1), 100)
            try:
                return focus(db, *args)
            finally:
                db.set_progress_handler(None, 0)

        with patch.object(landing_history, "_focus", bounded):
            self.assertEqual(self.check(), 6.)
            for key in ("kind", "run_id, kind", "run_id COLLATE NOCASE"):
                self.db.execute("DROP INDEX checks_run_id")
                self.db.execute(f"CREATE INDEX checks_run_id ON checks({key})")
                self.assertIsNone(self.check())
        self.assertEqual(locks, [(True, 0)] * 4)
        self.assertLess(len(ticks), 20)
        self.db.execute("DROP INDEX checks_run_id")
        insert = "INSERT INTO checks (run_id) VALUES ('fix-api')"
        self.db.executemany(insert, [()] * 124)
        self.assertEqual(self.check(), 6.)
        self.db.execute(insert)
        self.assertIsNone(self.check())

    def test_only_the_unchanged_open_seal_can_receive_a_prediction_once(self):
        self.db.execute(landing_history.SCHEMA)
        self.db.execute("ALTER TABLE landing_decisions ADD COLUMN verification_shadow TEXT COLLATE NOCASE")
        # A check inserted by the seal itself is beyond the original bound.
        self.db.execute("CREATE TRIGGER later AFTER UPDATE OF verification_shadow ON landing_decisions "
                        "BEGIN INSERT INTO checks SELECT * FROM checks WHERE rowid=1; END")
        self.assertEqual(self.check(), 6.)
        for change in ("after_check=after_check+1", "through_check=after_check", "finished_at=20",
                       "head_sha='other'", "verification_shadow=upper(verification_shadow)",
                       "verification_focus_s=7"):
            with self.subTest(change=change):
                self.db.execute("CREATE TRIGGER race AFTER UPDATE OF verification_shadow ON landing_decisions "
                                f"BEGIN UPDATE landing_decisions SET {change} WHERE rowid=NEW.rowid; END")
                self.assertEqual(self.check(), 7 if change == "verification_focus_s=7" else None)
                self.db.execute("DROP TRIGGER race")

    def test_failure_keeps_the_forecast_and_stops_still_propagate(self):
        self.db.execute(landing_history.SCHEMA)
        self.db.execute("CREATE TRIGGER refuse BEFORE UPDATE OF verification_focus_s ON landing_decisions "
                        "BEGIN SELECT RAISE(ROLLBACK, 'full'); END")
        with patch.object(landing_history, "_forecast", return_value=("{}", ("one.py",))):
            with self.start(scratch=self.root) as result:
                self.assertEqual(result.sample[-1], ("one.py",))
                self.assertIsNotNone(self.latest()["verification_shadow"])
                result.outcome = "fail"
            row = self.latest()
            self.assertEqual((row["verification_forecast"], row["outcome"]), ("{}", "fail"))
            self.assertNotIn("verification_focus_s", row)
            self.db.execute("DROP TRIGGER refuse")
            self.assertEqual(self.check(scratch=self.root), 6.)
        with (patch.object(landing_history, "_focus", side_effect=record.StopRequested),
              self.assertRaises(record.StopRequested)):
            self.check()
        self.assertIsNone(self.latest()["outcome"])
        self.assertIsNotNone(self.latest()["verification_shadow"])


class RepairSignals(Sandbox):
    CMD, BASE, TREE, HEAD = "run project tests", "a" * 40, "b" * 40, "c" * 40
    X, Y, Z = sorted(hashlib.sha256(c.encode()).hexdigest() for c in "xyz")
    SEAL = landing_history._shadow_payload("main", TREE, HEAD, (BASE, TREE, (CMD,)))
    ALERT = json.dumps({"v": 1, "labels": [X, Y, Z], "flaky": [Y], "attempts": [2, 2]})

    def sql(self, stmt, args=(), *, script=False, many=False):
        with closing(sqlite3.connect(history.path())) as db, db:
            return (db.executescript(stmt) if script else
                    db.executemany(stmt, args) if many else db.execute(stmt, args).lastrowid)

    def seed(self, encoding=None, extras=True, after=""):
        history.path().unlink(missing_ok=True)
        pre = f"PRAGMA encoding='{encoding}';" if encoding else ""
        cols = ("ALTER TABLE landing_decisions ADD COLUMN verification_shadow TEXT;"
                "ALTER TABLE landing_decisions ADD COLUMN verification_alert TEXT;" if extras else "")
        self.sql(f"{pre}{landing_history.SCHEMA};{landing_history._REPLAY_INDEX};{cols}{after}", script=True)

    def add(self, members=("prefix", "fix-api", "fix-two"), size=2, at=20, finish=42, *, line="main",
            decision="check", outcome="fail", seal=SEAL, alert=ALERT, tree=TREE, raw=False):
        return self.sql("INSERT INTO landing_decisions(line,run_id,tree_sha,head_sha,members,batch_size,decision,"
                        "started_at,finished_at,outcome,verification_shadow,verification_alert) VALUES(?,'fix-two',?,?,?,?,?,?,?,?,?,?)",
                        (line, tree, self.HEAD, members if raw else json.dumps(list(members)), size, decision, at, finish, outcome, seal, alert))

    def ask(self, run="fix-api", cmd=CMD, now=55, line="main"):
        return verification_repair.labels(line, run, cmd, now)

    def test_recall_boundaries_holds_lines_limit_and_no_fallback(self):
        self.seed()
        huge = "a" * 300000
        for row in (dict(members=("old",), size=1, at=10, finish=11, alert=huge), {},
                    dict(members=("unrelated",), size=1, at=43, finish=44, alert=huge),
                    dict(members=huge, size=None, at=45, finish=45, decision="hold", outcome=None, raw=True),
                    *(dict(members=("fix-api",), size=1, at=46, finish=47, line=l, outcome="pass") for l in ("other", "MAIN"))):
            self.add(**row)
        self.assertEqual([self.ask(now=n) for n in (55, 42, 20 + batch_replay.WINDOW)], [(self.X, self.Z)] * 3)
        self.sql("UPDATE landing_decisions SET verification_alert=CAST(x'ff' AS TEXT) WHERE started_at=43")
        self.assertEqual((self.ask(), {self.ask("prefix"), self.ask(cmd="other"), self.ask(now=41),
                          self.ask(now=21 + batch_replay.WINDOW), self.ask(line="other"), self.ask(line="MAIN")}),
                         ((self.X, self.Z), {()}))
        multi = landing_history._shadow_payload("main", self.TREE, self.HEAD, (self.BASE, self.TREE, (self.CMD, "x")))
        for spec in (dict(finish=None, outcome=None), dict(outcome="pass"), dict(outcome="short"), dict(tree="d" * 40),
                     dict(at=45, finish=44), dict(at=0, finish=44), dict(at=43, finish=60), dict(seal=None),
                     dict(seal=multi), dict(seal="{}"), dict(alert=None), dict(alert="{}"), dict(alert=huge),
                     dict(alert=json.dumps(dict(v=1, labels=[self.Z, self.X], flaky=[], attempts=[1]))),
                     dict(alert=json.dumps(dict(v=1, labels=[self.X], flaky=[self.X], attempts=[1]))),
                     dict(members=None, raw=True), dict(members="{bad", raw=True), dict(members=huge, raw=True),
                     dict(members=b'["o"]', raw=True), dict(members=("a", "a"), size=2),
                     dict(members=("o",), size=0), dict(members=("o",), size=2), None):
            rowid = self.add(**{"at": 43, "finish": 44, **(spec or {})})
            if spec is None:
                self.sql("UPDATE landing_decisions SET members=CAST(x'ff' AS TEXT) WHERE rowid=?", (rowid,))
            self.assertEqual(self.ask(), (), spec)
            self.sql("DELETE FROM landing_decisions WHERE rowid=?", (rowid,))
        self.sql("INSERT INTO landing_decisions(line,decision,started_at) VALUES(?,?,?)",
                 [("main", "probe", 48), ("main", "narrow", 48)] * 80 + [("main", "hold", 49)] * (batch_replay.LIMIT - 3), many=True)
        self.assertEqual(self.ask(), (self.X, self.Z))
        self.add(("other",), 1, 50, 50, decision="hold", outcome=None)
        self.assertEqual(self.ask(), ())

    def test_the_latest_batch_sharing_any_run_answers_for_all_of_them(self):
        def ask(*runs):
            return verification_repair.overlap("main", runs, self.CMD, 55)

        self.seed()
        one = json.dumps(dict(v=1, labels=[self.X], flaky=[], attempts=[1]))
        self.add()
        self.add(("fix-api", "fix-web"), 1, 43, 44, alert=one)
        self.assertEqual([ask(*runs) for runs in (("fix-api",), ("fix-api", "fix-web"), ("fix-two", "gone"),
                                                  ("gone",), (), ("fix-api", "a/b"))],
                         [(self.X, self.Z), (self.X,), (self.X, self.Z), (), (), ()])
        for doubt in (dict(outcome="pass"), dict(finish=None, outcome=None), dict(seal=None), dict(alert=None)):
            rowid = self.add(("fix-web",), 1, **{"at": 45, "finish": 46, **doubt})
            self.assertEqual((ask("fix-api", "fix-web"), ask("fix-api")), ((), (self.X, self.Z)), doubt)
            self.sql("DELETE FROM landing_decisions WHERE rowid=?", (rowid,))

    def test_refusals_schemas_indexes_snapshot_nonwaiting_encoding_and_stops(self):
        S, I, base = type("S", (str,), {}), type("I", (int,), {}), ["main", "fix-api", self.CMD, 55]
        with patch.object(history, "_connect") as connect:
            for i, vals in enumerate((("", " ", "m\0n", S("main"), None), ("", ".", "..", "a/b", "a\0b", "a\ud800", S("a")),
                                      (" ", "x\0y", "x\ud800", S(self.CMD)),
                                      (0, -1, True, False, float("nan"), float("inf"), 10**400, I(55), "55"))):
                self.assertEqual({verification_repair.labels(*base[:i], b, *base[i + 1:]) for b in vals}, {()})
            connect.assert_not_called()
        self.assertEqual(self.ask(), ())
        self.seed(extras=False, after="INSERT INTO landing_decisions(line,members,batch_size,decision,started_at,"
                  "finished_at,outcome) VALUES('main','[\"fix-api\"]',1,'check',20,42,'fail');")
        self.assertEqual(self.ask(), ())
        self.seed()
        rowid = self.add()
        for idx, want in ((None, ()), ("(started_at)", ()), ("(line)", ()), (f"(line,started_at) WHERE {landing_history.REPLAY}", ()),
                          (f"(line COLLATE NOCASE) WHERE {landing_history.REPLAY}", ()),
                          ("(line) WHERE /* ok */ decision IN ('hold','check')", (self.X, self.Z))):
            make = f"CREATE INDEX ak_landing_batch_replay ON landing_decisions{idx}" if idx else ""
            self.sql(f"DROP INDEX IF EXISTS ak_landing_batch_replay;{make}", script=True)
            self.assertEqual(self.ask(), want, idx)
        self.sql("INSERT INTO landing_decisions(line,decision,started_at) VALUES(?,'hold',5)", [(f"p-{n}",) for n in range(50)], many=True)
        self.sql("ANALYZE")
        self.assertEqual(self.ask(), (self.X, self.Z))
        with closing(sqlite3.connect(history.path())) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            self.assertEqual(self.ask(), ())
            writer.rollback()
            writer.execute("PRAGMA journal_mode=WAL")
            reader = history._connect(readonly=True)
            reader.set_trace_callback(lambda s: "ORDER BY rowid DESC" in s and writer.execute(
                "UPDATE landing_decisions SET outcome='pass' WHERE rowid=?", (rowid,)) and writer.commit())
            with patch.object(history, "_connect", return_value=reader):
                self.assertEqual(self.ask(), (self.X, self.Z))
            self.assertEqual(self.ask(), ())
        self.seed("UTF-16le")
        self.add()
        self.assertEqual(self.ask(), (self.X, self.Z))
        self.sql("UPDATE landing_decisions SET members=CAST(? AS TEXT) WHERE rowid=?",
                 ("a\ud800".encode("utf-16-le", "surrogatepass"), self.add(at=43, finish=44, members="x", raw=True)))
        self.assertEqual(self.ask(), ())
        for exc, stop in ((OSError("disk"), 0), (sqlite3.OperationalError("locked"), 0), (RuntimeError("boom"), 0),
                          (record.StopRequested("stop"), 1), (gitcall.Stopped("stop"), 1), (KeyboardInterrupt(), 1)):
            with patch.object(history, "_connect", side_effect=exc):
                self.assertRaises(type(exc), self.ask) if stop else self.assertEqual(self.ask(), ())

    def test_v2_file_projection_and_fail_closed_malformed_alerts(self):
        self.seed()
        w, f, g = (hashlib.sha256(c.encode()).hexdigest() for c in "wfg")
        labels = sorted((w, self.X, self.Y, self.Z))
        valid = json.dumps({"v": 2, "labels": labels, "flaky": [self.Y], "attempts": [1, 2],
                            "files": {w: f, self.X: f, self.Y: g}})
        self.add(alert=valid)
        exact = verification_result._alert(valid, "fail")
        self.assertEqual(exact, {"labels": labels, "flaky": [self.Y], "attempts": [1, 2]})
        self.assertEqual(self.ask(), tuple(h for h in labels if h != self.Y))
        self.assertEqual(verification_repair.overlap("main", ("fix-api",), self.CMD, 55, files=True),
                         tuple(sorted((f, self.Z))))
        self.assertIsNone(verification_result._alert(valid, "pass"))

        base = {"v": 2, "labels": [self.X, self.Z], "flaky": [self.Y], "attempts": [1]}
        dup = json.dumps({**base, "files": {self.X: f}})[:-2] + f',"{self.X}":"{g}"}}}}'
        malformed = [
            json.dumps(base),
            json.dumps({**base, "v": 1, "files": {self.X: f}}),
            json.dumps({**base, "v": 2.0, "files": {self.X: f}}),
            json.dumps({**base, "v": 3, "files": {self.X: f}}),
            json.dumps({**base, "extra": 1, "files": {self.X: f}}),
            json.dumps({**base, "files": {}}),
            json.dumps({**base, "files": []}),
            json.dumps({**base, "files": None}),
            json.dumps({**base, "files": {self.Y: g}}),
            json.dumps({**base, "files": {w: f}}),
            json.dumps({**base, "files": {self.X: f.upper()}}),
            json.dumps({**base, "files": {self.X: f[:-1]}}),
            json.dumps({**base, "files": {self.X: None}}),
            json.dumps({**base, "files": {self.X: self.X}}),
            json.dumps({**base, "files": {self.X: self.Z, self.Z: f}}),
            dup,
            valid + " " * verification_result.TEXT,
        ]
        for bad in malformed:
            with self.subTest(bad=bad[:120]):
                self.assertIsNone(verification_result._alert(bad, "fail"))
                rowid = self.add(at=43, finish=44, alert=bad)
                self.assertEqual(self.ask(), ())
                self.assertEqual(verification_repair.overlap("main", ("fix-api",), self.CMD, 55, files=True), ())
                self.sql("DELETE FROM landing_decisions WHERE rowid=?", (rowid,))


if __name__ == "__main__":
    unittest.main()
