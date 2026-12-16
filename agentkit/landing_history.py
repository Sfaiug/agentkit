"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs and any later runs sharing their answer.
The last `batch_size` share this decision. Only a `check` tests the stack whole.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.
"""

from collections.abc import Mapping, Set
from contextlib import closing, contextmanager, suppress
import json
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


def _observe(db, row, stack, now):
    if "batch_estimate" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
        db.execute("ALTER TABLE landing_decisions ADD COLUMN batch_estimate TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS ak_landing_batch_replay "
               f"ON landing_decisions(line) WHERE {REPLAY}")
    # Statistics from when there was only one line can favor scanning every line.
    line, *_, ready = stack
    bounds = ("FROM landing_decisions INDEXED BY ak_landing_batch_replay "
              f"WHERE {REPLAY} AND line=? AND rowid<? ORDER BY rowid DESC LIMIT ?")
    args = line, row, batch_replay.LIMIT
    # IF NOT EXISTS checks only the name. With the right index SQLite can return
    # rowids directly. A Column instruction means it must filter or sort rows.
    plan = db.execute("EXPLAIN SELECT rowid " + bounds, args)
    if any(op[1] == "Column" for op in plan):
        return
    rows = db.execute("SELECT decision, members, batch_size, started_at, finished_at, outcome "
                      + bounds, args).fetchall()
    rows.reverse()
    estimate = batch_replay.estimate(rows, ready, now)
    if estimate is not None:
        db.execute(
            "UPDATE landing_decisions SET batch_estimate=? WHERE rowid=? AND decision='hold' "
            "AND line=? AND run_id=? AND tree_sha=? AND members=? AND batch_size=? "
            "AND started_at=? AND batch_estimate IS NULL",
            (json.dumps(estimate, allow_nan=False), row, *stack, now))


def _checks_mark():
    try:
        with closing(history._connect(readonly=True)) as db:
            row = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM checks").fetchone()
    except Exception:
        return None
    return row[0] if row and type(row[0]) is int else None


def _record_maintenance(db, payload, row, stack, head, started, finished, after, through):
    line, run_id, tree, members, size = stack
    where = ("WHERE rowid=? AND line IS ? AND run_id IS ? AND tree_sha IS ? AND head_sha IS ? "
             "AND members IS ? AND batch_size IS ? AND decision='check' "
             "AND started_at=? AND finished_at=? AND outcome='pass' "
             "AND after_check=? AND through_check=? AND after_check<=through_check")
    args = (row, line, run_id, tree, head, members, size, started, finished, after, through)
    added = False
    if "maintenance" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
        # Acquire the write lock before checking and migrating so a first report is atomic.
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if "maintenance" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
            if not db.execute(f"SELECT 1 FROM landing_decisions {where}", args).fetchone():
                return
            db.execute("ALTER TABLE landing_decisions ADD COLUMN maintenance TEXT")
            added = True
    if not db.execute(f"UPDATE landing_decisions SET maintenance=? {where} AND maintenance IS NULL",
                      (payload, *args)).rowcount and added:
        db.rollback()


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
        return row, stack, now


def hold(line, run_id, tree, batch):
    _start(line, run_id, tree, batch, "hold")


@contextmanager
def check(directory, state, identity, decision, batch, *, collect=False):
    """Keep the start even if killed. An interrupted check has no returned outcome."""
    from . import gate
    head = identity["head_sha"]
    started = _start(state["waiting_on"]["line"], directory.name, identity["tree_sha"], batch,
                     decision, head)
    row, stack, started_at = started or (None, None, None)
    after = _checks_mark() if collect and decision == "check" and started else None
    result = SimpleNamespace(identity=identity, outcome=None, marks=[], maintenance=None)
    normal = False
    try:
        yield result
        normal = True
    finally:
        if row:
            finished = time.time()
            all_zero = False
            # A stopped command leaves a None mark even if its deadline expired
            # before it started. An empty command list returns with no marks.
            if result.outcome != "short":
                marks = result.marks
                if normal and after is not None:
                    valid = seen = False
                    with suppress(Exception):
                        valid = not isinstance(marks, (str, bytes, bytearray, memoryview, Mapping, Set))
                    for mark in marks:
                        seen = True
                        if not gate.ran_to_end(mark):
                            result.outcome = None
                            valid = False
                            break
                        valid = valid and type(mark) is int and mark == 0
                    all_zero = valid and seen
                elif not all(map(gate.ran_to_end, marks)):
                    result.outcome = None
            updated = history._write(lambda db: db.execute(
                "UPDATE landing_decisions SET finished_at=?, outcome=?, "
                "through_check=(SELECT COALESCE(MAX(rowid), 0) FROM checks) WHERE rowid=?",
                (finished, result.outcome, row)).rowcount)
            if updated == 1 and normal and after is not None:
                with suppress(Exception):
                    if all_zero and result.outcome == "pass":
                        report = getattr(result, "maintenance", None)
                        if isinstance(report, dict):
                            payload = json.dumps(report, allow_nan=False)
                            through = _checks_mark()
                            if through is not None and after <= through:
                                history._write(lambda db: _record_maintenance(
                                    db, payload, row, stack, head, started_at, finished,
                                    after, through))
