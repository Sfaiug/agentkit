"""`history.findings` asks whether a row was raised before of its own run's rows only, through an
index its first read of a history makes: four times the findings cost about four times the work.
That read asks for history's lock to make it and never waits for it, and no write makes it."""

import fcntl
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import history, waiter
from fixtures.sandbox import Sandbox


class Findings(Sandbox):
    def keep(self, runs):       # each run's finding, raised in two rounds, and no index yet
        names = [f"fix-api-{n}" for n in range(runs)]
        with closing(history._connect()) as connection, connection:
            connection.execute("DELETE FROM findings")
            connection.execute("DROP INDEX IF EXISTS findings_by_run")
            connection.executemany("INSERT OR REPLACE INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, 'api.py', 'finding', 'curl', 1000)",
                                   [(name, round_) for name in names for round_ in (1, 2)])

    def read(self, runs):       # every finding of theirs, the second round's raised again
        rows = history.findings(0, 2000)
        self.assertEqual(sorted(row["raised_again"] for row in rows), [0] * runs + [1] * runs)

    def scanned(self, runs):    # read all the same where that read could make no index
        self.read(runs)
        with closing(history._connect(readonly=True)) as connection:
            self.assertFalse(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'findings_by_run'").fetchall())

    def steps(self, runs):      # SQLite's work to read the findings of that many runs, index and all
        self.keep(runs)
        done, connect = [0], sqlite3.connect

        def counted(*args, **kw):
            connection = connect(*args, **kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection
        with patch.object(sqlite3, "connect", counted):
            self.read(runs)
        return done[0]

    def test_four_times_the_findings_cost_about_four_times_the_work(self):
        self.assertLess(self.steps(600), 8 * self.steps(150))

    def test_a_read_behind_a_writer_scans_without_waiting_for_it(self):
        self.keep(100)
        flock = fcntl.flock

        def at_once(file, operation):       # a wait behind the writer below would never end
            self.assertTrue(operation & fcntl.LOCK_NB, "the read waits for history's lock")
            return flock(file, operation)
        with history.path().with_suffix(".lock").open("a") as writer:
            flock(writer, fcntl.LOCK_EX)
            with patch.object(fcntl, "flock", at_once):
                self.scanned(100)

    def test_a_history_with_no_room_for_the_index_keeps_a_write_and_is_read(self):
        self.keep(100)
        connect = waiter.connect

        def full(database):     # not one page more than it has
            connection = connect(database)
            pages = connection.execute("PRAGMA page_count").fetchone()[0]
            connection.execute(f"PRAGMA max_page_count={pages}").fetchone()
            return connection
        with patch.object(waiter, "connect", full):
            history.update_run("fix-api-0", final_state="fail")
            self.scanned(100)
        self.assertEqual(history.get("fix-api-0")["final_state"], "fail")


if __name__ == "__main__":
    unittest.main()
