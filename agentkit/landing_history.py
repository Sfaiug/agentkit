"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs and any later runs sharing their answer.
The last `batch_size` share this decision. Only a `check` tests the stack whole.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.
"""

from contextlib import closing, contextmanager
import json
import sqlite3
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


def past_edits(repo, paths, since, before):
    """Distinct merges per test blamed in [since, before) whose run also edited a path.
    A shared edit suggests a test to run, without attributing the failure to that file.
    """
    merges = {}
    if not paths:
        return merges
    try:
        with closing(history._connect(readonly=True)) as db:
            for test, sha, files in db.execute(
                    "SELECT t.test, r.merge_sha, r.task_files FROM test_reds t "
                    "JOIN runs r USING (run_id) WHERE r.repo=? AND t.kind='landing' "
                    "AND t.flaky=0 AND t.at>=? AND t.at<? AND r.finished_at IS NOT NULL "
                    "AND r.merge_sha!='' AND r.task_files IS NOT NULL", (repo, since, before)):
                try:
                    changed = json.loads(files)
                except (TypeError, ValueError, RecursionError):
                    continue
                if isinstance(changed, list) and any(
                        isinstance(path, str) and path in paths for path in changed):
                    merges.setdefault(test, set()).add(sha)
    except (OSError, sqlite3.Error):
        return {}
    return merges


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
            # A stopped command leaves a None mark even if its deadline expired
            # before it started. An empty command list returns with no marks.
            if result.outcome != "short" and not all(map(gate.ran_to_end, result.marks)):
                result.outcome = None
            history._write(lambda db: db.execute(
                "UPDATE landing_decisions SET finished_at=?, outcome=?, "
                "through_check=(SELECT COALESCE(MAX(rowid), 0) FROM checks) WHERE rowid=?",
                (finished, result.outcome, row)))
