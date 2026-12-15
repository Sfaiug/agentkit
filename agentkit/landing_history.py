"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs and any later runs sharing their answer.
The last `batch_size` share this decision. Only a `check` tests the stack whole.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.
"""

from contextlib import closing, contextmanager, suppress
import json
import re
import sqlite3
import time
from types import SimpleNamespace

from . import batch_replay, history

REPLAY = "decision IN ('hold','check')"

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


def _replay_index(db):
    # IF NOT EXISTS checks only the name. Even a partial index on line can include
    # every probe. SQLite exposes the filter only in the stored definition.
    keys = db.execute(
        "SELECT lower(x.name), upper(x.coll), lower(i.sql) FROM sqlite_master i, "
        "pragma_index_xinfo(i.name) x WHERE lower(i.name)='ak_landing_batch_replay' "
        "AND i.type='index' AND x.key").fetchall()
    if len(keys) != 1 or keys[0][:2] != ("line", "BINARY"):
        return False

    # SQLite can quote identifiers on rename.
    def compact(predicate):
        return re.sub(r'[\s"`\[\]()]', '', predicate)

    return compact(keys[0][2].partition("where")[2]) == compact(REPLAY.lower())


def _observe(db, row, stack, now):
    if "batch_estimate" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
        db.execute("ALTER TABLE landing_decisions ADD COLUMN batch_estimate TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS ak_landing_batch_replay "
               f"ON landing_decisions(line) WHERE {REPLAY}")
    if not _replay_index(db):
        return

    # Statistics from when there was only one line can favor scanning every line.
    line, *_, ready = stack
    rows = db.execute(
        "SELECT decision, members, batch_size, started_at, finished_at, outcome "
        "FROM landing_decisions INDEXED BY ak_landing_batch_replay "
        f"WHERE {REPLAY} AND line=? AND rowid<? ORDER BY rowid DESC LIMIT ?",
        (line, row, batch_replay.LIMIT)).fetchall()
    rows.reverse()
    estimate = batch_replay.estimate(rows, ready, now)
    if estimate is not None:
        db.execute(
            "UPDATE landing_decisions SET batch_estimate=? WHERE rowid=? AND decision='hold' "
            "AND line=? AND run_id=? AND tree_sha=? AND members=? AND batch_size=? "
            "AND started_at=? AND batch_estimate IS NULL",
            (json.dumps(estimate, allow_nan=False), row, *stack, now))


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
                f"AND {REPLAY}) AND decision='hold' "
                "AND tree_sha=? AND members=? AND batch_size=?", (now, *stack)).rowcount:
            return
        row = db.execute(
            "INSERT INTO landing_decisions (line, run_id, tree_sha, members, batch_size, "
            "decision, head_sha, started_at, finished_at, after_check) "
            "SELECT ?1, run_id, ?3, ?4, ?5, ?6, ?7, ?8, "
            "CASE WHEN ?6='hold' THEN ?8 END, "
            "CASE WHEN ?6!='hold' THEN (SELECT COALESCE(MAX(rowid), 0) FROM checks) END "
            "FROM runs WHERE run_id=?2", (*stack, decision, head, now))
        if row.rowcount:
            return row.lastrowid, stack

    if inserted := history._write(write):
        row, stack = inserted
        if decision == "hold":
            # Even a full database on the extra write must leave the hold committed.
            with suppress(Exception):
                history._write(lambda db: _observe(db, row, stack, now))
        return row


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
