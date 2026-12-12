"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs and any later runs sharing their answer.
The last `batch_size` share this decision. Only a `check` tests the stack whole.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.
"""

from contextlib import contextmanager
import json
import time
from types import SimpleNamespace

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


def _start(line, run_id, tree, batch, decision, head=None):
    now = time.time()

    def write(db):
        db.execute(SCHEMA)
        members, size = batch or ([run_id], 1)
        stack = line, run_id, tree, json.dumps(members), size
        # A fresh rebase can give each poll of the same held tree a different commit.
        # Keep the first and last sightings, never guessing when the hold lifted.
        if decision == "hold" and db.execute(
                "UPDATE landing_decisions SET finished_at=? WHERE rowid=("
                "SELECT MAX(rowid) FROM landing_decisions WHERE line=? AND run_id=? "
                "AND decision IN ('hold','check')) AND decision='hold' "
                "AND tree_sha=? AND members=? AND batch_size=?", (now, *stack)).rowcount:
            return
        row = db.execute(
            "INSERT INTO landing_decisions (line, run_id, tree_sha, members, batch_size, "
            "decision, head_sha, started_at, finished_at, after_check) "
            "SELECT ?1, run_id, ?3, ?4, ?5, ?6, ?7, ?8, "
            "CASE WHEN ?6='hold' THEN ?8 END, "
            "CASE WHEN ?6!='hold' THEN (SELECT COALESCE(MAX(rowid), 0) FROM checks) END "
            "FROM runs WHERE run_id=?2", (*stack, decision, head, now))
        return row.lastrowid if row.rowcount else None

    return history._write(write)


def hold(line, run_id, tree, batch):
    _start(line, run_id, tree, batch, "hold")


@contextmanager
def check(directory, state, identity, decision, batch):
    """Keep the start even if killed. An interrupted check has no returned outcome."""
    from . import gate
    row = _start(state["waiting_on"]["line"], directory.name, identity["tree_sha"], batch,
                 decision, identity["head_sha"])
    result = SimpleNamespace(identity=identity, outcome=None, marks=[])
    try:
        yield result
    finally:
        if row:
            finished = time.time()
            # A stopped check can send a member to its fixer. Only the final command
            # marks tell us it ran to completion, including after a successful retry.
            returned = result.marks and all(map(gate.ran_to_end, result.marks))
            if not returned and result.outcome != "short":
                result.outcome = None
            history._write(lambda db: db.execute(
                "UPDATE landing_decisions SET finished_at=?, outcome=?, "
                "through_check=(SELECT COALESCE(MAX(rowid), 0) FROM checks) WHERE rowid=?",
                (finished, result.outcome, row)))
