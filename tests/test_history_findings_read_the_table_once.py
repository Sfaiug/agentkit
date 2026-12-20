"""`history.findings` tells which rows an earlier blocking round of their run raised before from
one more read of the table: four times the findings cost about four times the work."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import history
from fixtures.sandbox import Sandbox

ROWS = ((1, "api.py", "finding", 0), (2, "api.py", "finding", 1000),    # raised before the days read
        (1, "cli.py", "follow-up", 1000), (2, "cli.py", "finding", 1000),   # not by a blocking round
        (1, None, "finding", 1000), (2, None, "finding", 1000))     # no path to have raised


class Findings(Sandbox):
    def steps(self, runs):      # SQLite's work to read the findings of that many runs
        names, connection = [f"fix-api-{n}" for n in range(runs)], history._connect()
        with connection:
            connection.execute("DELETE FROM findings")
            connection.executemany("INSERT OR REPLACE INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", [(name,) for name in names])
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, ?, ?, 'curl', ?)",
                                   [(name, *row) for name in names for row in ROWS])
        connection.close()
        done, connect = [0], history._connect

        def counted(**kw):
            connection = connect(**kw)
            connection.set_progress_handler(lambda: done.__setitem__(0, done[0] + 1), 100)
            return connection
        with patch.object(history, "_connect", counted):
            rows = history.findings(500, 2000)
        self.assertEqual(len(rows), 5 * runs)
        self.assertEqual([row["path"] for row in rows if row["raised_again"]], ["api.py"] * runs)
        return done[0]

    def test_four_times_the_findings_cost_about_four_times_the_work(self):
        self.assertLess(self.steps(400), 8 * self.steps(100))

    def test_each_run_is_recognised_once_per_read(self):
        self.steps(3)
        sandbox = {"repo": "/home/acme/.agentkit/tmp/shop"}
        saved = {}
        with patch.object(history.record, "saved", side_effect=lambda d: saved.get(Path(d).name)) as read:
            for hidden in ("fix-api-0", "fix-api-1"):
                saved.clear()
                saved[hidden] = sandbox
                rows = history.findings(500, 2000)
                self.assertEqual(len(rows), 10)
                self.assertFalse(any(row["run_id"] == hidden for row in rows))
                self.assertCountEqual([Path(call.args[0]).name for call in read.call_args_list],
                                      ["fix-api-0", "fix-api-1", "fix-api-2"])
                read.reset_mock()


if __name__ == "__main__":
    unittest.main()
