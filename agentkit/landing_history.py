"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs in order, the last `batch_size` sharing this check.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.
"""

from contextlib import contextmanager
import json
import time

from . import history

SCHEMA = """
CREATE TABLE IF NOT EXISTS landing_decisions (
    line TEXT,
    run_id TEXT,
    tree_sha TEXT,
    head_sha TEXT,
    members TEXT,
    batch_size INTEGER,
    decision TEXT,
    started_at REAL,
    finished_at REAL,
    outcome TEXT,
    after_check INTEGER,
    through_check INTEGER
)
"""


def _start(line, tree, members, batch_size, decision, head=None):
    now = time.time()

    def write(db):
        db.execute(SCHEMA)
        stack = line, tree, json.dumps(members), batch_size
        # A fresh rebase can give each poll of the same held tree a different commit.
        # Keep the first and last sightings, never guessing when the hold lifted.
        if decision == "hold" and db.execute(
                "UPDATE landing_decisions SET finished_at=? WHERE rowid=("
                "SELECT MAX(rowid) FROM landing_decisions WHERE line=?) AND decision='hold' "
                "AND tree_sha=? AND members=? AND batch_size=?", (now, *stack)).rowcount:
            return
        row = db.execute(
            "INSERT INTO landing_decisions (line, tree_sha, members, batch_size, run_id, "
            "decision, head_sha, started_at, finished_at, after_check) "
            "SELECT ?, ?, ?, ?, run_id, ?, ?, ?, ?, "
            "CASE WHEN ?='check' THEN (SELECT COALESCE(MAX(rowid), 0) FROM checks) END "
            "FROM runs WHERE run_id=?",
            (*stack, decision, head, now, now if decision == "hold" else None, decision, members[-1]))
        return row.lastrowid if row.rowcount else None

    return history._write(write)


def hold(line, tree, members, batch_size):
    _start(line, tree, members, batch_size, "hold")


@contextmanager
def check(line, identity, members, batch_size):
    """Keep the start even if killed. An interrupted check has no returned outcome."""
    row = _start(line, identity["tree_sha"], members, batch_size, "check", identity["head_sha"])
    result = {}
    try:
        yield result
    finally:
        if row:
            finished = time.time()
            history._write(lambda db: db.execute(
                "UPDATE landing_decisions SET finished_at=?, outcome=?, "
                "through_check=(SELECT COALESCE(MAX(rowid), 0) FROM checks) WHERE rowid=?",
                (finished, result.get("outcome"), row)))
