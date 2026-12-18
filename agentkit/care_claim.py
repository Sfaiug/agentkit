"""One maintenance request per measured landing, and one active request per repository.

A request lives on the passing check that measured it: the repository while it is active, and its
key and child for good once complete, so no other checkout can spend that measured file again.
A read that cannot tell raises sqlite3.Error; None means there is none.
"""

from contextlib import closing
import re
import sqlite3

from . import landing_history

_CLAIM = "care_repository", "care_key", "care_child"
# Every column SCHEMA declares, then the report a passing check adds.
_TICKET = ("rowid", *re.findall(r"^ +(\w+)", landing_history.SCHEMA, re.M), "maintenance")
_SAME = " AND ".join(f"{field} IS :{field}" for field in _TICKET)
_END = {"complete": "care_repository=NULL",
        "unused": "care_repository=NULL, care_key=NULL, care_child=NULL"}


def ticket(db, line):
    """The newest hold or check of `line` as stored: (rowid, SCHEMA's columns, maintenance)."""
    return _one(db, f"SELECT {', '.join(_TICKET)} FROM landing_decisions INDEXED BY "
                f"ak_landing_batch_replay WHERE line=? AND {landing_history.REPLAY} "
                "ORDER BY rowid DESC LIMIT 1", (line,))


def held(db, repository):
    """(key, child) of the request active for `repository`."""
    return _find(db, "care_repository", repository, "care_key, care_child")


def asked(db, key):
    """The child requested for `key`, active or complete."""
    found = _find(db, "care_key", key, "care_child")
    return found and found[0]


def _find(db, column, value, fields):
    # Only a request adds the columns: without them nothing was ever requested.
    if _one(db, "SELECT 1 FROM pragma_table_info('landing_decisions') WHERE name=?", (column,)):
        return _one(db, f"SELECT {fields} FROM landing_decisions INDEXED BY ak_{column} "
                    f"WHERE {column}=?", (value,))


def _one(db, sql, args):
    with closing(db.cursor()) as cursor:
        cursor.row_factory = None
        return cursor.execute(sql, args).fetchone()


def reserve(db, line, row, repository, key, child, prior=None):
    """True only once this committed `repository`'s request of `key` for `child` on `row`: a
    ticket of `line`, unchanged and still its newest decision, of a passing check with a report.
    `prior`, (key, child, "complete" or "unused"), first ends that active request of `repository`:
    complete keeps its key and child for good, unused refunds both."""
    if db.in_transaction or not row or row[1] != line:
        return False
    wait, = _one(db, "PRAGMA busy_timeout", ())
    try:
        # Never wait: a busy writer may be another checkout taking this very request.
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN IMMEDIATE")
        indexed, = _one(db, "SELECT count(*) FROM pragma_index_list('landing_decisions') "
                        'WHERE "unique" AND partial AND name IN (?, ?, ?)', [f"ak_{c}" for c in _CLAIM])
        if indexed < len(_CLAIM):
            # First use. Once an index is dropped, its column is still there and this fails.
            for column in _CLAIM:
                db.execute(f"ALTER TABLE landing_decisions ADD COLUMN {column} TEXT")
                db.execute(f"CREATE UNIQUE INDEX ak_{column} ON landing_decisions({column}) "
                           f"WHERE {column} IS NOT NULL")
        if prior:
            old_key, old_child, status = prior
            if db.execute(f"UPDATE landing_decisions SET {_END[status]} WHERE care_repository=? "
                          "AND care_key=? AND care_child=?",
                          (repository, old_key, old_child)).rowcount != 1:
                return False
        if db.execute(
                "UPDATE landing_decisions SET care_repository=:repository, care_key=:key, "
                f"care_child=:child WHERE {_SAME} AND decision='check' AND outcome='pass' "
                "AND maintenance IS NOT NULL AND care_key IS NULL AND NOT EXISTS (SELECT 1 "
                "FROM landing_decisions INDEXED BY ak_landing_batch_replay "
                f"WHERE line=:line AND {landing_history.REPLAY} AND rowid>:rowid)",
                dict(zip(_TICKET, row), repository=repository, key=key, child=child)).rowcount == 1:
            db.commit()
            return True
    except sqlite3.Error:
        pass
    finally:
        if db.in_transaction:
            db.rollback()
        db.execute(f"PRAGMA busy_timeout={wait}")
    return False
