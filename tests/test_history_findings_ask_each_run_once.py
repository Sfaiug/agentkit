"""`history.findings` asks whether a row was raised before of its own run's rows only, so the
board of a home that has kept months of history still prints: its work grows with the findings."""

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import history
from fixtures.sandbox import Sandbox


class Findings(Sandbox):
    def steps(self, runs):      # SQLite's work to read the findings of that many runs
        now, connection = time.time(), history._connect()
        with connection:
            connection.execute("DELETE FROM findings")
            for n in range(runs):
                connection.execute("INSERT OR REPLACE INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", (f"fix-api-{n}",))
                connection.executemany(
                    "INSERT INTO findings (run_id, round, path, kind, proof, at) "
                    "VALUES (?, ?, 'api.py', 'finding', 'curl', ?)",
                    [(f"fix-api-{n}", round_, now) for round_ in (1, 2)])
        connection.close()
        done, connect = [0], history._connect

        def counted(**kw):
            connection = connect(**kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection

        with patch.object(history, "_connect", counted):
            rows = history.findings(now - 60, now + 60)
        self.assertEqual(sorted(row["raised_again"] for row in rows), [0] * runs + [1] * runs)
        return done[0]

    def test_four_times_the_findings_cost_about_four_times_the_work(self):
        few, many = self.steps(150), self.steps(600)
        self.assertLess(many, 8 * few)


if __name__ == "__main__":
    unittest.main()
