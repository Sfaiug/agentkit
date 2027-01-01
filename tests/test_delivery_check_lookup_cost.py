"""The cost of starting a check and reading suite pace and landings as history grows."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import SHM, Sandbox
from agentkit import history

SUITE = "python3 suite.py"
CHECK = ("INSERT INTO checks (run_id, kind, tree, command, exit, rerun, started_at, finished_at) "
         "VALUES (?, ?, CAST(? AS TEXT), CAST(? AS TEXT), ?, ?, ?, ?)")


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
    row = history._started(db, (run, 1, "done-when", tree, command, "host", 1, 2, 0, None))
    return db.execute("SELECT rerun FROM checks WHERE rowid=?", (row,)).fetchone()[0]


class CheckLookup(Sandbox):
    def setUp(self):
        # Building the same disposable histories on disk writes about 50 MiB per run.
        super().setUp(directory=SHM)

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

    def test_a_whole_suite_behind_its_merges_counts_like_one_before_them(self):
        runs = ("fix-api", "fix-web", "fix-app")
        with closing(history._connect()) as db, db:
            old_history(db)
            db.executemany("INSERT INTO runs (run_id, repo, final_state) VALUES (?, 'acme', 'pass')",
                           [(run,) for run in runs[1:]])
            splits(db, [(run, run, 20, 2) for run in runs])
            db.execute("UPDATE checks SET kind='tip'")
        self.pace()
        self.assertEqual(history.test_audit("acme")[1], 20)

    def test_first_go_ignores_the_same_command_in_other_runs(self):
        history.start_run("fix-web", repo="acme")
        self.assert_bounded(self.first)

    def test_one_pull_request_skips_unrelated_findings(self):
        insert = "INSERT INTO findings (run_id, round, line) VALUES (?, ?, ?)"
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.FINDINGS_SCHEMA)
            db.executemany(insert, [("old", 1, n) for n in range(500)])
        self.assertEqual(len(history.run_findings("old")), 500)  # before the first upgrade
        with closing(history._connect()) as db, db:
            db.execute("ANALYZE findings")  # every row still belongs to one run
            db.executemany(insert, [("fix-api", 2, 1), ("fix-api", 1, 7), ("fix-api", 1, 4)])

        def lookup():
            self.assertEqual([row["line"] for row in history.run_findings("fix-api")], [7, 4, 1])
            self.assertEqual(history.run_findings("fix-web"), [])

        small = steps(lookup)
        with closing(history._connect()) as db, db:
            db.executemany(insert, ((f"other-{n}", 1, n) for n in range(9500)))
        self.assertLess(steps(lookup), 4 * small)

    def test_running_ids_skip_finished_history(self):
        insert = "INSERT INTO runs (run_id, repo, final_state) VALUES (?, 'acme', ?)"
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            # Insertion order is not the order of the IDs.
            db.executemany(insert, [(run, "running") for run in ("fix-web", "fix-app", "add-api")])
            version = db.execute("PRAGMA schema_version").fetchone()
        self.assertEqual(history.running(), ["fix-web", "fix-app", "add-api"])
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("PRAGMA schema_version").fetchone(), version)
        history.finish_run("fix-app", final_state="pass")  # the first write upgrades
        with closing(history._connect()) as db, db:
            db.execute("ANALYZE")  # half of the rows are running
        self.assertEqual(history.running(), ["fix-web", "add-api"])
        history.start_run("fix-api", repo="acme")  # ended before, now running again

        def lookup():
            self.assertEqual(history.running(), ["fix-api", "fix-web", "add-api"])

        small = steps(lookup)
        with closing(history._connect()) as db, db:
            db.executemany(insert, ((f"old-{n}", "pass") for n in range(10000)))
        self.assertLess(steps(lookup), 2 * small)

    def test_expiring_readings_skips_the_five_weeks_that_stay(self):
        def reading(at):
            return ("acme", "default", "weekly", 30, None, None, at, "probe", None, None)

        now = 1_800_000_000
        cutoff = now - history.READINGS_KEPT_FOR
        insert = "INSERT INTO meter_readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        with closing(history._connect()) as db, db:
            db.execute(insert, reading(cutoff))
            db.execute("ANALYZE")

        def measure(start, end):
            with closing(history._connect()) as db, db:
                db.execute(insert, reading(cutoff - 1))
                db.executemany(insert, (reading(cutoff + i) for i in range(start, end)))
            fresh = now - end
            with patch.object(history.time, "time", return_value=now):
                cost = steps(lambda: history.keep_readings([reading(fresh)]))
            with closing(history._connect()) as db:
                rows = db.execute("SELECT at FROM meter_readings WHERE at <= ? OR at = ? ORDER BY at",
                                  (cutoff, fresh)).fetchall()
                self.assertEqual(rows, [(cutoff,), (fresh,)])
            return cost

        small = measure(1, 501)
        self.assertLess(measure(501, 10001), 4 * small)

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
            self.assertEqual(history.landing_checks("acme", "a" * 12), [])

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

    def test_audit_breaks_ties_by_first_eligible_check_after_skipping_newer_partials(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            db.execute(history.TEST_REDS_SCHEMA)
            db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, ?)",
                           [("fix-web", "acme"), ("partial", "acme"), ("away", "other")])
            db.execute("INSERT INTO test_reds (run_id, test, at) VALUES ('fix-api', 'api', 0)")
            db.executemany(CHECK, [
                # The time index visits fix-api first, but its earliest row is a rerun.
                ("fix-api", "landing", "a", "AK_SHARD=1/2 café", 0, 1, 10, 90),
                ("fix-web", "landing", "a", "AK_SHARD=1/2 café", 1, 0, 150, 190),
                ("fix-api", "landing", "a", "AK_SHARD=1/2 café", 0, 0, 100, 200),
                ("fix-api", "landing", "a", "AK_SHARD=2/2 café", 0, 0, 110, 200),
                ("fix-web", "landing", "a", "AK_SHARD=2/2 café", 0, 0, 140, 200),
                ("fix-web", "landing", "a", "AK_SHARD=1/2 cafe", 0, 0, 170, 200),
                ("fix-web", "landing", "a", "AK_SHARD=2/2 cafe", 0, 0, 170, 200),
                # An older whole split in the newest run must not end the search.
                ("partial", "landing", "a", "AK_SHARD=1/2 old", 0, 0, 170, 180),
                ("partial", "landing", "a", "AK_SHARD=2/2 old", 0, 0, 170, 180),
                ("partial", "landing", "b", "AK_SHARD=1/2 café", 0, 0, 280, 300),
                ("partial", "landing", "b", "AK_SHARD=2/2 café", 137, 0, 280, 310),
                ("partial", "landing", "b", "AK_SHARD=2/2 café", 0, 1, 280, 400),
                ("partial", "landing", "b", "AK_SHARD=2/2 cafe", 0, 0, 280, 320),
                ("partial", "landing", "c", "AK_SHARD=2/2 café", 0, 0, 280, 330),
                ("partial", "landing", "c", "AK_SHARD=1/2 café", 0, 0, 500, 450),
                ("partial", "landing", "c", "AK_SHARD=1/2 café", 0, 0, 500, "bad"),
                ("partial", "landing", "c", "AK_SHARD=1/2 café", 0, 0, 500, float("inf")),
                *[("away", "landing", "a", f"AK_SHARD={k}/2 café", 0, 0, -100, 600)
                  for k in (1, 2)]])
            version = db.execute("PRAGMA schema_version").fetchone()

        before = history.test_audit("acme")
        self.assertEqual(before[1:], (50, 400 / 86400))
        with closing(history._connect(readonly=True)) as db:
            self.assertEqual(db.execute("PRAGMA schema_version").fetchone(), version)
        with closing(history._connect()) as db:
            self.assertEqual([r[2] for r in db.execute("PRAGMA index_info(checks_split_times)")],
                             ["finished_at", "started_at", "run_id"])
        self.assertEqual(history.test_audit("acme"), before)
        for index in ("sharded_runs", "checks_split_runs", "checks_run_id", "checks_split_times"):
            with closing(history._connect()) as db:
                db.execute(f"DROP INDEX {index}")
            self.assertEqual(history.test_audit("acme"), before)

    def test_audit_uses_times_but_no_damaged_text_from_ineligible_checks(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            old_history(db)
            db.executemany(CHECK, [
                ("fix-api", "done-when", "a", b"AK_SHARD=1/2 x\x80", 0, 0, 1, 2),
                ("fix-api", "landing", b"\x80", "AK_SHARD=1/2 x", 0, 1, 2, 9),
                ("fix-api", "landing", "b", b"AK_SHARD=1/2 x\x80", 124, 0, 2, 10),
                ("fix-api", "landing", "b", "AK_SHARD=1/2 x", 0, 0, 3, 6),
                ("fix-api", "landing", "b", "AK_SHARD=2/2 x", 0, 0, 3, 8)])
            db.execute("INSERT INTO checks (run_id, kind, command, exit, rerun, started_at, finished_at) "
                       "VALUES ('fix-api', 'landing', 'AK_SHARD=1/2 x', CAST(X'80' AS TEXT), 0, 2, 11)")
        self.assertEqual(history.test_audit("acme"), ({}, 4, 10 / 86400))
        with closing(history._connect()):
            pass
        self.assertEqual(history.test_audit("acme"), ({}, 4, 10 / 86400))

    def test_rebuilding_checks_clears_old_shards_and_tracks_new_ones(self):
        with closing(history._connect()) as db, db:
            old_history(db)
            splits(db, [("fix-api", "old", 80, 0)])
            db.execute("DROP TABLE checks")
        with closing(history._connect()) as db, db:
            self.assertEqual(db.execute("SELECT has_shards FROM runs").fetchone(), (0,))
            splits(db, [("fix-api", "new", 20, 0)])
            self.assertEqual(db.execute("SELECT has_shards FROM runs").fetchone(), (1,))
        self.assertEqual(history.test_audit("acme")[1], 20)

    def test_audit_recovers_shards_recorded_without_the_insert_trigger(self):
        with closing(history._connect()) as db, db:
            old_history(db)
            db.execute("DROP TRIGGER shards_add_check")
            splits(db, [("fix-api", "whole", 20, 0)])
        self.assertEqual(history.test_audit("acme")[1], 20)
        with closing(history._connect()) as db:
            self.assertEqual(db.execute("SELECT has_shards FROM runs").fetchone(), (1,))

    def test_audit_tracks_shards_finished_or_moved_after_insertion(self):
        with closing(history._connect()) as db, db:
            old_history(db)
            db.executemany(CHECK, [("fix-api", "landing", "a", f"AK_SHARD={k}/2 x", 0, 0, 1, None)
                                   for k in (1, 2)])
        self.assertEqual(history.test_audit("acme"), ({}, None, 0))
        with closing(history._connect()) as db, db:
            db.execute("UPDATE checks SET finished_at=21")
        self.assertEqual(history.test_audit("acme"), ({}, 20, 20 / 86400))
        with closing(history._connect()) as db, db:
            db.execute("UPDATE checks SET run_id='moved'")
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('moved', 'other')")
            self.assertEqual(db.execute("SELECT run_id FROM runs WHERE has_shards=1").fetchall(),
                             [("moved",)])
        self.assertEqual(history.test_audit("other"), ({}, 20, 20 / 86400))
        with closing(history._connect()) as db, db:
            db.execute("DELETE FROM checks")
            self.assertIsNone(db.execute("SELECT 1 FROM runs WHERE has_shards=1").fetchone())

    def test_audit_reads_only_commands_of_contending_runs_even_with_stale_statistics(self):
        with closing(history._connect()) as db, db:
            old_history(db)
            splits(db, [("fix-api", "whole", 80, 0)])
            db.execute("ANALYZE")
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('partial', 'acme')")
            db.executemany(CHECK, [("partial", "landing", "a", f"AK_SHARD={k}/3 x", 0, 0, 90, 100)
                                   for k in (1, 2)])

        def commands_read(more):
            with closing(history._connect()) as db, db:
                db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'acme')",
                               ((f"old-{n}",) for n in more))
                splits(db, ((f"old-{n}", "old", 20, 0) for n in more))
                db.executemany(CHECK, (("fix-api", "done-when", "a", "AK_SHARD=1/1 ü", 0, 0, 1, 2)
                                       for _ in more))
            commands = 0

            def decode(raw):
                nonlocal commands
                if raw.startswith(b"AK_SHARD="):
                    commands += 1
                return raw.decode()

            with closing(history._connect(readonly=True)) as db:
                db.text_factory = decode
                with patch.object(history, "_connect", return_value=db):
                    self.assertEqual(history.test_audit("acme"), ({}, 80, 99 / 86400))
            return commands

        self.assertEqual(commands_read(range(100)), 4)
        self.assertEqual(commands_read(range(100, 3000)), 4)
        with closing(history._connect()) as db, db:
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('away', 'other')")
            splits(db, [("away", "other", 120, 0)])
        self.assertEqual(commands_read(()), 4)

    def test_audit_skips_runs_without_shards_in_empty_and_shared_history(self):
        def measure(expected):
            return steps(lambda: self.assertEqual(history.test_audit("acme"), expected))

        with closing(history._connect()) as db, db:
            old_history(db)
        empty = measure(({}, None, 0))
        with closing(history._connect()) as db, db:
            splits(db, [("fix-api", "whole", 20, 0)])
            db.execute("ANALYZE")
        expected = ({}, 20, 20 / 86400)
        small = measure(expected)
        with closing(history._connect()) as db, db:
            old = [(f"old-{n}",) for n in range(10000)]
            db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'acme')", old)
            db.executemany("INSERT INTO checks (run_id, command) VALUES (?, 'suite')", old)
        self.assertLess(measure(expected), 2 * small)
        with closing(history._connect()) as db, db:
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('away', 'other')")
            db.execute("INSERT INTO test_reds (run_id, test, at) VALUES ('away', 'api', 0)")
        self.assertLess(measure(expected), 2 * small)
        with closing(history._connect()) as db, db:
            splits(db, [("away", "other", 60, 0)])
        self.assertLess(measure(expected), 2 * small)
        with closing(history._connect()) as db, db:
            db.execute("DELETE FROM checks WHERE run_id IN ('fix-api', 'away')")
        self.assertLess(measure(({}, None, 0)), 2 * empty)

    def test_audit_skips_other_projects_shards_even_between_a_partial_and_the_winner(self):
        peers = [f"away-{n}" for n in range(10000)]
        with closing(history._connect()) as db, db:
            old_history(db)
            splits(db, [("fix-api", "whole", 20, 0)])
            db.execute("ANALYZE")
            db.execute("INSERT INTO runs (run_id, repo) VALUES ('partial', 'acme')")
            db.execute(CHECK, ("partial", "landing", "a", "AK_SHARD=1/2 x", 0, 0, 90, 100))
            db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'away')",
                           ((run,) for run in peers))
            # Interleaved IDs defeat skipping ranges of unrelated runs in either index.
            db.executemany("INSERT INTO runs (run_id, repo) VALUES (?, 'acme')",
                           ((run + "-local",) for run in peers))

        def measure(runs, count):
            with closing(history._connect()) as db, db:
                db.executemany(CHECK, (
                    (run, "landing", f"{count}-{end}", f"AK_SHARD={k}/{count} x", 0, 0, 40, end)
                    for run in runs for end in (60, 120) for k in range(1, count + 1)))
            return steps(lambda: self.assertEqual(history.test_audit("acme"), ({}, 20, 90 / 86400)))

        small = measure(peers[:100], 4)
        self.assertLess(measure(peers[:100], 32), 2 * small)
        self.assertLess(measure(peers[100:], 4), 2 * small)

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
