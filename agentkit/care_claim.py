"""One maintenance request per measured landing, and one active request per repository.

A request lives on the passing check that measured it: the repository while it is active, and its
key and child for good once complete, so no other checkout can spend that measured file again.
A read that cannot tell raises sqlite3.Error; None means there is none.
"""

from contextlib import closing, suppress
import re
import sqlite3

from .landing_history import REPLAY, SCHEMA

_CLAIM = "care_repository", "care_key", "care_child"
# Every column SCHEMA declares, then the report a passing check adds.
_TICKET = ("rowid", *re.findall(r"^ +(\w+)", SCHEMA, re.M), "maintenance")
# What each index must find from its key alone.
_LOOKUP = {"ak_landing_batch_replay": f"line=:line AND {REPLAY} AND rowid>:rowid",
           **{f"ak_{column}": f"{column}=:{column}" for column in _CLAIM}}
_ACTIVE = "FROM landing_decisions INDEXED BY ak_care_repository WHERE care_repository=:repository"
# Free unless some landing holds it, aside from the active one when an unused prior refunds it.
_FREE = ("AND NOT EXISTS (SELECT 1 FROM landing_decisions INDEXED BY ak_care_{0} WHERE care_{0}=:{0} "
         "AND NOT (:unused AND care_repository IS :repository)) ")
# One statement, so SQLite applies all of it or none, whatever stops it. It finds the ticket's
# landing and the active one by rowid: statistics from a smaller history cannot make that a scan.
_RESERVE = (
    "UPDATE landing_decisions AS landing SET "
    "care_repository=CASE landing.rowid WHEN :rowid THEN :repository END, "
    "care_key=CASE WHEN landing.rowid=:rowid THEN :key WHEN :unused THEN NULL ELSE care_key END, "
    "care_child=CASE WHEN landing.rowid=:rowid THEN :child WHEN :unused THEN NULL ELSE care_child END "
    f"FROM (SELECT :rowid AS id UNION SELECT rowid {_ACTIVE}) AS found WHERE landing.rowid=found.id "
    f"AND (SELECT care_key, care_child {_ACTIVE}) IS (:old_key, :old_child) "
    "AND EXISTS (SELECT 1 FROM landing_decisions WHERE "
    + " AND ".join(f"{field} IS :{field}" for field in _TICKET)
    + " AND decision='check' AND outcome='pass' AND maintenance IS NOT NULL "
    "AND (care_key IS NULL OR :unused AND care_repository=:repository)) "
    "AND NOT EXISTS (SELECT 1 FROM landing_decisions INDEXED BY ak_landing_batch_replay "
    f"WHERE {_LOOKUP['ak_landing_batch_replay']}) " + _FREE.format("key") + _FREE.format("child"))


def ticket(db, line):
    """The newest hold or check of `line` as stored: (rowid, SCHEMA's columns, maintenance)."""
    _seeks(db, "ak_landing_batch_replay")
    fields = _TICKET if _has(db, "maintenance") else (*_TICKET[:-1], "NULL")
    found = _rows(db, f"SELECT {', '.join(fields)} FROM landing_decisions INDEXED BY "
                  f"ak_landing_batch_replay WHERE line=? AND {REPLAY} ORDER BY rowid DESC LIMIT 1",
                  (line,))
    return found[0] if found else None


def held(db, repository):
    """(key, child) of the request active for `repository`."""
    return _find(db, "care_repository", repository, "care_key, care_child")


def asked(db, key):
    """The child requested for `key`, active or complete."""
    found = _find(db, "care_key", key, "care_child")
    return found and found[0]


def _find(db, column, value, fields):
    # Only a request adds the column: without it nothing was ever requested.
    if _has(db, column):
        _seeks(db, f"ak_{column}")
        found = _rows(db, f"SELECT {fields} FROM landing_decisions INDEXED BY ak_{column} "
                      f"WHERE {column}=?", (value,))
        return found[0] if found else None


def _has(db, name, kind="table_info"):
    return bool(_rows(db, f"SELECT 1 FROM pragma_{kind}('landing_decisions') WHERE name=?", (name,)))


def _seeks(db, *indexes):
    # A same-named index built another way makes SQLite read and filter rows: a Column step.
    for index in indexes:
        plan = _rows(db, f"EXPLAIN SELECT rowid FROM landing_decisions INDEXED BY {index} "
                     f"WHERE {_LOOKUP[index]}", dict.fromkeys(_TICKET + _CLAIM, ""))
        if any(step[1] == "Column" for step in plan):
            raise sqlite3.OperationalError(f"{index} cannot find {_LOOKUP[index]} by its key")


def _rows(db, sql, args):
    with closing(db.cursor()) as cursor:
        cursor.row_factory = None
        return cursor.execute(sql, args).fetchall()


def reserve(db, line, row, repository, key, child, prior=None):
    """True only once this committed `repository`'s request of `key` for `child` on `row`: a
    ticket of `line`, unchanged and still its newest decision, of a passing check with a report.
    `prior`, (key, child, "complete" or "unused"), first ends that active request of `repository`:
    complete keeps its key and child for good, unused refunds both."""
    old_key, old_child, end = prior or (None, None, "complete")
    args = dict(zip(_TICKET, row or ()), repository=repository, key=key, child=child,
                old_key=old_key, old_child=old_child, unused={"complete": 0, "unused": 1}[end])
    if db.in_transaction or not row or row[1] != line:
        return False
    try:
        wait, = _rows(db, "PRAGMA busy_timeout", ())[0]
    except sqlite3.Error:
        return False
    level, changes = db.isolation_level, db.total_changes
    # Each statement commits alone: the next request makes any column or index one left unmade.
    db.isolation_level = None
    try:
        # Never wait: a busy writer may be another checkout taking this very request.
        db.execute("PRAGMA busy_timeout=0")
        for column in _CLAIM:
            if not _has(db, f"ak_{column}", "index_list"):
                if not _has(db, column):
                    db.execute(f"ALTER TABLE landing_decisions ADD COLUMN {column} TEXT")
                db.execute(f"CREATE INDEX ak_{column} ON landing_decisions({column}) "
                           f"WHERE {column} IS NOT NULL")
        _seeks(db, *_LOOKUP)
        db.execute(_RESERVE, args)
    except sqlite3.Error:
        pass
    finally:
        db.isolation_level = level
        with suppress(sqlite3.Error):
            db.execute(f"PRAGMA busy_timeout={wait}")
    # SQLite counts the change only once committed, even when it reports an error after.
    return db.total_changes > changes
