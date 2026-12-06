"""`history.findings` finds what an earlier round raised by passing every finding once and putting
the stretches of the table a run's findings lie in to the rows of that run alone: four times the
runs cost about four times the work, findings that lie together are put to a row in one statement,
history keeps no index of them, and 199,998 from before the days read are passed in 4 MiB of
SQLite's memory."""

import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import history
from fixtures.sandbox import Sandbox


class Findings(Sandbox):
    def keep(self, runs, at=1000, rounds=2, proof="curl"):      # each run's finding, round by round
        names = [f"fix-api-{n}" for n in runs]
        with closing(history._connect()) as connection, connection:
            connection.executemany("INSERT INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, 'api.py', 'finding', ?, ?)",
                                   [(name, round_, proof.format(round_), at)
                                    for round_ in range(1, rounds + 1) for name in names])

    def read(self, runs):       # every finding of these days, the second round's raised again
        rows = history.findings(500, 2000)
        self.assertEqual(sorted((row["round"], row["raised_again"]) for row in rows),
                         [(1, 0)] * runs + [(2, 1)] * runs)

    def steps(self, runs):      # SQLite's work to read the findings of that many runs
        done, connect = [0], sqlite3.connect

        def counted(*args, **kw):
            connection = connect(*args, **kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection
        with patch.object(sqlite3, "connect", counted):
            self.read(runs)
        return done[0]

    def test_four_times_the_runs_cost_about_four_times_the_work(self):
        self.keep(range(150))
        few = self.steps(150)
        self.keep(range(150, 600))
        self.assertLess(self.steps(600), 8 * few)

    def test_findings_that_lie_together_are_put_to_a_row_in_one_statement(self):
        self.keep(range(1), rounds=200, proof="curl {}")    # each its own, so none raises another
        ran, connect = [], sqlite3.connect

        def traced(*args, **kw):
            connection = connect(*args, **kw)
            connection.set_trace_callback(ran.append)
            return connection
        with patch.object(sqlite3, "connect", traced):
            rows = history.findings(500, 2000)
        self.assertEqual([row["raised_again"] for row in rows], [0] * 200)
        self.assertLess(len(ran), 2 * 200)      # a statement for each pair of them would be 40,000

    def test_history_keeps_no_index_of_them(self):      # not from its writers, nor from the read
        self.keep(range(100))
        self.read(100)
        with closing(history._connect(readonly=True)) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type = 'index' "
                                                "AND tbl_name = 'findings'").fetchall(), [])

    def test_findings_from_before_the_days_read_are_passed_in_little_of_sqlites_memory(self):
        self.keep(range(1, 100_000), at=0)      # 199,998 of other runs, from before the days read
        self.keep(range(1))
        with closing(sqlite3.connect(":memory:")) as any_connection:
            # 4 MiB of memory for SQLite, whichever connection of this process asks, from here on
            any_connection.execute("PRAGMA hard_heap_limit=4194304")
        self.read(1)


if __name__ == "__main__":
    unittest.main()
