"""The cost of starting a check and reading suite pace and landings as history grows."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import history

SUITE = "python3 suite.py"


def old_history(db):
    db.execute(history.SCHEMA)
    db.execute(history.CHECKS_SCHEMA)
    db.execute("INSERT INTO runs (run_id, repo, final_state) VALUES ('fix-api', 'acme', 'pass')")


def splits(db, observations):
    db.executemany(
        "INSERT INTO checks (run_id, repository_id, split_id, kind, command, place, "
        "started_at, finished_at, prepare_seconds, exit, rerun, narrow) "
        "VALUES (?, 'acme', ?, 'landing', ?, 'host', 10, ?, ?, 0, 0, 0)",
        ((run, split, f"AK_SHARD={k}/2 {SUITE}", 10 + wall, prep if k == 1 else None)
         for run, split, wall, prep in observations for k in (1, 2)))


def steps(lookup):
    """Count SQLite progress after opening each real connection."""
    connect, ticks = history._connect, 0

    def progress():
        nonlocal ticks
        ticks += 1

    def counted(**kw):
        db = connect(**kw)
        db.set_progress_handler(progress, 10)
        return db

    with patch.object(history, "_connect", counted):
        lookup()
    return ticks


def start(db, command, tree=None, run="fix-api"):
    row = history._started(db, (run, 1, "done-when", tree, command, "host", 1, 2, 0))
    return db.execute("SELECT rerun FROM checks WHERE rowid=?", (row,)).fetchone()[0]


class CheckLookup(Sandbox):
    def assert_bounded(self, lookup):
        def measure(more):
            runs = [f"other-{n}" for n in more]
            with closing(history._connect()) as db, db:
                db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'other')",
                               ((run,) for run in runs))
                db.executemany("INSERT INTO checks (run_id, command, repository_id) "
                               "VALUES (?, ?, 'other')", ((run, SUITE) for run in runs))
            return steps(lookup)

        small = measure(range(500))
        self.assertLess(measure(range(500, 10000)), 4 * small)

    def first(self):
        with closing(history._connect()) as db:   # roll back so both are first goes
            self.assertEqual(start(db, SUITE, run="fix-web"), 0)

    def pace(self):
        self.assertEqual(history.suite_pace("acme", SUITE, 4), ({"host": 10}, {"host": 2}))

    def test_first_go_ignores_the_same_command_in_other_runs(self):
        history.start_run("fix-web", repo="acme")
        self.assert_bounded(self.first)

    def previous_splits(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            for name, kind in history.CHECK_MIGRATIONS:
                db.execute(f"ALTER TABLE checks ADD COLUMN {name} {kind}")
            splits(db, [("fix-api", f"split-{n}", seconds, n)
                        for n, seconds in enumerate((20, 200, 16), 1)])

    def test_pace_ignores_newer_runs_of_another_project(self):
        self.previous_splits()
        self.pace()    # a read before the first writer adds indexes
        self.assert_bounded(self.pace)

    def test_pace_reads_only_the_last_100_runs_of_the_project(self):
        def measure(older):
            with patch.object(history, "path", return_value=self.root / f"{older}.db"):
                with closing(history._connect()) as db, db:
                    old = [f"old-{n}" for n in range(older)]
                    recent = [f"recent-{n}" for n in range(100)]
                    db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'acme')",
                                   ((run,) for run in old + recent))
                    splits(db, ((run, run, 60, 8) for run in old))
                    # Including or omitting even one run shifts both medians.
                    splits(db, ((run, run, 16, 1) for run in recent[:50]))
                    splits(db, ((run, run, 24, 3) for run in recent[50:]))
                    db.execute("ANALYZE")
                return steps(self.pace)

        self.assertLess(measure(10000), 4 * measure(500))

    def test_first_go_with_statistics_from_a_single_run(self):
        self.previous_splits()
        with closing(history._connect()) as db, db:
            db.execute("ANALYZE checks")
        history.start_run("fix-web", repo="acme")
        self.assert_bounded(self.first)

    def test_landings_do_not_rescan_checks_for_each_finished_run(self):
        self.previous_splits()
        with closing(history._connect()) as db, db:
            db.execute("ANALYZE")  # every check still belongs to one run

        def lookup():
            self.assertFalse(history.has_landing_check("acme"))
            self.assertEqual(history.landing_checks("acme"), [])

        def measure(more):
            runs = [(f"run-{n}",) for n in more]
            with closing(history._connect()) as db, db:
                db.executemany("INSERT INTO runs (run_id, repo, finished_at) VALUES (?, 'acme', 1)",
                               runs)
                db.executemany("INSERT INTO checks (run_id, kind) VALUES (?, 'chosen')", runs)
            return steps(lookup)

        small = measure(range(100))
        larger = measure(range(100, 500))
        self.assertLess(larger, 10 * small)
        with closing(history._connect()) as db, db:
            db.execute("INSERT INTO runs (run_id, repo, finished_at) VALUES ('fix-web', 'other', 1)")
            db.executemany("INSERT INTO checks (run_id, kind) VALUES ('fix-web', 'chosen')",
                           [()] * 20000)
        self.assertLess(steps(lookup), 2 * larger)
        with closing(history._connect()) as db, db:
            db.executemany("INSERT INTO runs (run_id, repo, finished_at) VALUES (?, 'other', 1)",
                           ((f"old-{n}",) for n in range(20000)))
        self.assertLess(steps(lookup), 2 * larger)

    def test_pace_with_statistics_from_a_single_run(self):
        self.previous_splits()
        with closing(history._connect()) as db, db:
            # At analysis time every check belongs to this project and runs has one row.
            db.executemany("INSERT INTO checks (run_id, repository_id) VALUES ('fix-api', 'acme')",
                           [()] * 200)
            db.execute("ANALYZE")
        self.assert_bounded(self.pace)

    def test_tied_audit_budgets_follow_check_order_even_when_runs_started_in_reverse(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('fix-web', 'acme')")
            db.executemany(
                "INSERT INTO checks (run_id, tree, kind, command, exit, rerun, started_at, finished_at) "
                "VALUES (?, 'tree', 'landing', ?, 0, 0, ?, 200)",
                [(run, f"AK_SHARD={k}/2 {SUITE}", began)
                 for run, began in (("fix-web", 112), ("fix-api", 172)) for k in (1, 2)])
        self.assertEqual(history.test_audit("acme")[1], 88)
        with closing(history._connect()):
            pass
        self.assertEqual(history.test_audit("acme")[1], 88)

    def test_only_a_writer_upgrades_old_checks_and_keeps_their_rerun_history(self):
        commands = f"echo ready\n{SUITE}\necho done"
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            db.execute("INSERT INTO checks (run_id, command) VALUES ('fix-api', ?)", (commands,))
            db.execute("INSERT INTO checks (run_id, kind, tree, exit, finished_at) "
                       "VALUES ('fix-api', 'chosen', 'tree', 0, 2)")
            version = db.execute("PRAGMA schema_version").fetchone()

        self.assertEqual(history.suite_pace("acme", SUITE, 4), ({}, {}))
        self.assertTrue(history.check_passed("fix-api", "chosen", "tree"))
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("PRAGMA schema_version").fetchone(), version)

        with closing(history._connect()) as db:
            rows = db.execute("SELECT rowid, command, repository_id FROM checks ORDER BY rowid")
            self.assertEqual(rows.fetchall(), [(1, commands, None), (2, None, None)])
            self.assertEqual(start(db, SUITE, "tree"), 0)
            self.assertEqual(start(db, "suite.py"), 0)
            self.assertEqual(start(db, SUITE), 1)


if __name__ == "__main__":
    unittest.main()
