"""`history.findings` finds what an earlier round raised in one pass over the table, so the board
of a home that has kept months of history still prints: its work grows with the findings, their
proofs go through no temporary file, and it reads no proof that none of its rows waits for."""

import contextlib
import resource
import sys
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import history
from fixtures.sandbox import Sandbox

MONTHS = 90 * 86400


class Findings(Sandbox):
    def keep(self, findings):       # each a (run, round, path, proof, at), in place of any kept
        with contextlib.closing(history._connect()) as connection, connection:
            connection.execute("DELETE FROM findings")
            connection.executemany("INSERT OR REPLACE INTO runs (run_id, repo, final_state) "
                                   "VALUES (?, 'acme', 'pass')", {(run,) for run, *_ in findings})
            connection.executemany("INSERT INTO findings (run_id, round, path, kind, proof, at) "
                                   "VALUES (?, ?, ?, 'finding', ?, ?)", findings)

    def read(self, now):    # the rows around `now` raised again or not, SQLite's work, Python's most held
        work, connect = [0], history._connect

        def counted(**kw):
            connection = connect(**kw)
            connection.set_progress_handler(lambda: work.__setitem__(0, work[0] + 1), 100)
            return connection

        tracemalloc.start()
        try:
            with patch.object(history, "_connect", counted):
                rows = history.findings(now - 60, now + 60)
            return [row["raised_again"] for row in rows], work[0], tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    def test_four_times_the_findings_cost_about_four_times_the_work(self):
        now, works = time.time(), []
        for runs in (150, 600):
            self.keep([(f"fix-api-{n}", round_, "api.py", "curl", now)
                       for n in range(runs) for round_ in (1, 2)])
            again, work, _ = self.read(now)
            self.assertEqual(sorted(again), [0] * runs + [1] * runs)
            works.append(work)
        self.assertLess(works[1], 8 * works[0])

    def test_months_of_proofs_need_no_temporary_file(self):
        now = time.time()
        proofs = [f"curl {n} " + "x" * 2048 for n in range(4096)]      # 8 MiB, raised months ago
        self.keep([("fix-api", 1, "api.py", proof, now - MONTHS) for proof in proofs]
                  + [("fix-api", 2, "api.py", proofs[0], now)])
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, hard))      # no file grows past 1 MiB
        try:
            again, _, _ = self.read(now)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        self.assertEqual(again, [1])

    def test_a_proof_no_row_waits_for_is_never_read(self):
        now, long = time.time(), "x" * (1 << 20)
        self.keep([("older-api", 1, "api.py", "curl " + long, now - MONTHS),    # another run's
                   ("fix-api", 1, "web.py", "curl " + long, now - MONTHS),      # another path's
                   ("fix-api", 1, "api.py", "curl", now - MONTHS),
                   ("fix-api", 1, "api.py", "wget " + long, now - MONTHS),      # past what raised it
                   ("fix-api", 2, "api.py", "curl", now)])
        again, _, held = self.read(now)
        self.assertEqual(again, [1])
        self.assertLess(held, len(long))


if __name__ == "__main__":
    unittest.main()
