"""A new hold keeps only what the line could tell it when it began."""

from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import batch_replay, history, landing_history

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


if __name__ == "__main__":
    unittest.main()
