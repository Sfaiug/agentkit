"""The narrow landing reruns history recorded under one landing line's completed full checks.

What the producers flagged, never a verdict on whether history is whole:
gate._run_suite marks its isolated landing reruns narrow, and history.check marks a command
already run on its tree in its run rerun (gate.run_done_when's other narrow path is kind
chosen).  A command, test name or pass/fail text never selects or classifies a check.
"""

import sqlite3

# A full check of landing line ?1 that finished within [?2, ?3].
COMPLETED = ("d.line=?1 AND d.decision='check' AND d.outcome IN ('pass','fail','over') "
             "AND d.finished_at BETWEEN ?2 AND ?3")


def _clock(name):
    return f"CASE WHEN typeof(k.{name}) IN ('integer','real') THEN k.{name} END"


def _named(stored, encoding):
    """Whether an identity's stored text names anything: well formed in the database's
    encoding, holding no NUL, not blank."""
    try:
        text = stored.decode(encoding)
    except UnicodeDecodeError:
        return False
    return "\0" not in text and bool(text.strip())


def retries(db, window):
    """Each rerun's (requested_at, started_at) once, in rowid order, a clock that is no number
    None: a landing check flagged narrow and rerun, of a COMPLETED decision in `window` (line,
    since, now) by its exact run and head, after_check < rowid <= through_check.  None where
    SQLite cannot read all of it: an older schema, no checks_run_id, any refused read."""
    try:
        encoding = db.execute("PRAGMA encoding").fetchone()[0]     # what CAST AS BLOB gives
        rows = db.execute(
            f"SELECT DISTINCT k.rowid, {_clock('requested_at')}, {_clock('started_at')}, "
            "CAST(d.run_id AS BLOB), CAST(d.head_sha AS BLOB) "
            # Stale statistics can favour reading every check: so decisions come first, each
            # seeks its run and bounds, and a check's flags are tested with the head, as flags
            # tested alone can have SQLite read every check into a Bloom filter.
            "FROM landing_decisions d CROSS JOIN checks k INDEXED BY checks_run_id "
            f"WHERE {COMPLETED} AND typeof(d.run_id)='text' AND typeof(d.head_sha)='text' "
            "AND typeof(d.after_check)='integer' AND typeof(d.through_check)='integer' "
            "AND d.after_check>=0 AND k.run_id=d.run_id AND k.rowid>d.after_check "
            "AND k.rowid<=d.through_check AND d.head_sha=CASE WHEN k.kind='landing' "
            "AND k.narrow=1 AND k.rerun=1 THEN k.tree END ORDER BY k.rowid", window).fetchall()
    except (sqlite3.Error, MemoryError):    # an opcode limit refuses a statement as no memory
        return None
    return [(requested, started) for _, requested, started, run, head in rows
            if _named(run, encoding) and _named(head, encoding)]
