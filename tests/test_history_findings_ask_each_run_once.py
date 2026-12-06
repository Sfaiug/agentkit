"""`history.findings` finds what an earlier round raised by putting each blocking finding of a run
to the rows of that run alone, through a table of those rows in memory: four times the runs cost
about four times the work, rounds written in turn cost what runs written whole do, a finding is put
to all the rows of its run in one statement, history keeps no index of them, and what no row
waits for is passed in 12 MiB of SQLite's memory, a proof of 13 MiB too."""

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
    def keep(self, runs, at=1000, rounds=2, proof="curl", whole=False):
        """Each run's finding, a round after another: the runs' rounds in turn, or each run `whole`."""
        names = [f"fix-api-{n}" for n in runs]
        each = [(name, round_, proof.format(round_), at)
                for round_ in range(1, rounds + 1) for name in names]
        with closing(history._connect()) as connection, connection:
            connection.executemany("INSERT INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, 'api.py', 'finding', ?, ?)",
                                   sorted(each) if whole else each)

    def read(self, runs, again=(0, 1)):     # every finding of these days, raised `again` round by round
        rows = history.findings(500, 2000)
        self.assertEqual(sorted((row["round"], row["raised_again"]) for row in rows),
                         sorted([*enumerate(again, 1)] * runs))

    def steps(self, *read):     # SQLite's work for that read
        done, connect = [0], sqlite3.connect

        def counted(*args, **kw):
            connection = connect(*args, **kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection
        with patch.object(sqlite3, "connect", counted):
            self.read(*read)
        return done[0]

    def test_four_times_the_runs_cost_about_four_times_the_work(self):
        self.keep(range(150))
        few = self.steps(150)
        self.keep(range(150, 600))
        self.assertLess(self.steps(600), 8 * few)

    def test_rounds_written_in_turn_cost_what_runs_written_whole_do(self):
        own = {"rounds": 3, "proof": "curl {}"}     # each round its own finding, so none raises another
        self.keep(range(160), whole=True, **own)
        whole = self.steps(160, (0, 0, 0))
        for first in range(160, 320, 32):       # as many runs again, thirty-two at a time in turn
            self.keep(range(first, first + 32), **own)
        self.assertLess(self.steps(320, (0, 0, 0)) - whole, 1.25 * whole)

    def test_a_finding_is_put_to_all_the_rows_of_its_run_in_one_statement(self):
        self.keep(range(1, 300), at=0)      # other runs' from before the days read are put to none
        self.keep(range(1), rounds=200, proof="curl {}")
        ran, connect = [], sqlite3.connect

        def traced(*args, **kw):
            connection = connect(*args, **kw)
            connection.set_trace_callback(ran.append)
            return connection
        with patch.object(sqlite3, "connect", traced):
            self.read(1, (0,) * 200)
        self.assertLess(len(ran), 3 * 200)      # a statement for each pair of them would be 40,000

    def test_history_keeps_no_index_of_them(self):      # not from its writers, nor from the read
        self.keep(range(100))
        self.read(100)
        with closing(history._connect(readonly=True)) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type = 'index' "
                                                "AND tbl_name = 'findings'").fetchall(), [])

    def test_what_no_row_waits_for_is_passed_in_12_mib_of_sqlites_memory(self):
        self.keep(range(1, 100_000), at=0)      # 199,998 of other runs, from before the days read
        with closing(history._connect()) as connection, connection:
            connection.execute("INSERT INTO runs (run_id, repo, final_state) "
                               "VALUES ('fix-api', 'acme', 'pass')")
            connection.executemany(     # and, past what raised the row read, a proof of 13 MiB
                "INSERT INTO findings (run_id, round, path, kind, proof, at) "
                "VALUES ('fix-api', ?, 'api.py', 'finding', ?, ?)",
                [(1, "curl", 0), (1, "x" * (13 << 20), 0), (2, "curl", 1000)])
        with closing(sqlite3.connect(":memory:")) as any_connection:
            # 12 MiB of memory for SQLite, whichever connection of this process asks, from here on
            any_connection.execute("PRAGMA hard_heap_limit=12582912")
        self.assertEqual([row["raised_again"] for row in history.findings(500, 2000)], [1])


if __name__ == "__main__":
    unittest.main()
