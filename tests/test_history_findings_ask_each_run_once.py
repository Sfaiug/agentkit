"""`history.findings` asks whether a row was raised before of its own run's rows only, also on a
database written before its index: four times the findings cost about four times the work."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import history
from fixtures.sandbox import Sandbox


class Findings(Sandbox):
    def steps(self, runs):      # SQLite's work to read the findings of that many runs
        names, connection = [f"fix-api-{n}" for n in range(runs)], history._connect()
        with connection:
            connection.execute("DELETE FROM findings")
            connection.execute("DROP INDEX IF EXISTS findings_by_run")    # as an older ak left it
            connection.executemany("INSERT OR REPLACE INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, 'api.py', 'finding', 'curl', 1000)",
                                   [(name, round_) for name in names for round_ in (1, 2)])
        connection.close()
        done, connect = [0], history._connect

        def counted(**kw):
            connection = connect(**kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection
        with patch.object(history, "_connect", counted):
            rows = history.findings(0, 2000)
        self.assertEqual(sorted(row["raised_again"] for row in rows), [0] * runs + [1] * runs)
        return done[0]

    def test_four_times_the_findings_cost_about_four_times_the_work(self):
        self.assertLess(self.steps(600), 8 * self.steps(150))


if __name__ == "__main__":
    unittest.main()
