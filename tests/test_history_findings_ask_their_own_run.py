"""`history.findings` asks whether a row was raised before of its own run's rows only, through an
index the read makes for itself in memory: four times the runs cost about four times the work,
history keeps no index of them, and a hundred thousand findings need no temporary file."""

import resource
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
    def keep(self, runs, at=1000):      # each of those runs' finding, raised in two rounds
        names = [f"fix-api-{n}" for n in runs]
        with closing(history._connect()) as connection, connection:
            connection.executemany("INSERT INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, 'api.py', 'finding', 'curl', ?)",
                                   [(name, round_, at) for name in names for round_ in (1, 2)])

    def read(self, runs):       # every finding of these days, the second round's raised again
        rows = history.findings(500, 2000)
        self.assertEqual(sorted(row["raised_again"] for row in rows), [0] * runs + [1] * runs)

    def steps(self, runs):      # SQLite's work to read the findings of that many runs, index and all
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

    def test_history_keeps_no_index_of_them(self):      # not from its writers, nor from the read
        self.keep(range(100))
        self.read(100)
        with closing(history._connect(readonly=True)) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type = 'index' "
                                                "AND tbl_name = 'findings'").fetchall(), [])

    def test_a_hundred_thousand_findings_need_no_temporary_file(self):
        self.keep(range(1))
        self.keep(range(1, 50_000), at=0)       # all but the first run's from before the days read
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, hard))      # no file grows past 1 MiB
        try:
            self.read(1)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


if __name__ == "__main__":
    unittest.main()
