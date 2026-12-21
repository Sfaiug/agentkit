"""How a maintenance request ended, in `care_claim.reserve`'s prior endings, if it did.

"unused" refunds it: an interrupted launch left only its staging, no record and no history row, so
nothing can start its child.  "complete" frees its repository and keeps its key spent: the child's
record and history row agree it was not needed or merged.  Any other ending, or anything this
cannot tell, keeps the request.
"""

from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
import re
import sqlite3
import stat

from . import config, gc, record, retention

# What the launch stages before its child's first record, each by its kind and whether it holds
# anything: the task, the log nobody wrote to yet and the folder its regression test goes in.
_STAGED = {"task.md": (stat.S_IFREG, True), "log.txt": (stat.S_IFREG, False),
           "regression": (stat.S_IFDIR, False)}
_RECORD_BYTES = 8 << 20     # far past any real record: a larger one is not read under the lock


def classify(db, key, child, now):
    """"unused" for the staging of `key`'s maintenance `child` and nothing else, "complete" once
    that child ended with nothing left to do, otherwise None.

    For a caller holding `watch.state_lock`, so no launch writes meanwhile, at the wall time
    `now`.  A history `db` inside a transaction may read an older history, so it gives None.  The
    staging is a folder of the private runs folder, reached through no link, each file of it
    by one name alone, and no older than the collector keeps a run (`gc.RUN_DIR_AGE`).  This only
    reads.
    """
    # Its every folder is looked at before any is entered: a link may lead anywhere, even a mount
    # that never answers, while the caller holds the watcher's lock.
    if not _named(key, child) or db.in_transaction or not retention.safe(config.RUNS):
        return None
    try:
        # Only an index of run_id alone, byte for byte, finds the child's one row and reads no other.
        if db.execute("SELECT name, coll FROM pragma_index_xinfo('sqlite_autoindex_runs_1') "
                      "WHERE key").fetchall() != [("run_id", "BINARY")]:
            return None
        row = db.execute("SELECT final_state, started_at, finished_at FROM runs INDEXED BY "
                         "sqlite_autoindex_runs_1 WHERE run_id=? COLLATE BINARY",
                         (child,)).fetchone()
        with _opened(config.RUNS) as (runs, top), _opened(child, runs) as (directory, found):
            if top.st_mode & 0o077:
                return None
            if row:
                saved = _record(directory, child, found, top)
                return "complete" if _delivered(saved, key, child, *row, now) else None
            return "unused" if (
                now - gc.RUN_DIR_AGE <= found.st_mtime <= now
                and record.unwritten(directory) == _STAGED.keys()
                and all(_staged(directory, name) for name in _STAGED)) else None
    except (OSError, RecursionError, ValueError, sqlite3.Error):
        return None


def _delivered(saved, key, child, final, began, finished, now):
    """Whether `key`'s `child` recorded in `saved` the delivery its history row (`final`, `began`,
    `finished`) tells.  Neither ending is ever resumed (`transitions.needs_recovery`), whatever
    mark an earlier resume left on the record."""
    if not isinstance(saved, dict) or not isinstance(followup := saved.get("followup"), dict):
        return False
    started, ended = saved.get("started_at"), saved.get("finished_at")
    return (followup.get("care") == key and saved.get("run_id") == child
            and saved.get("state") == final
            and (final == "not_needed" or final == "pass" and saved.get("merged") is True)
            and all(map(record.finite_number, (began, started, finished, ended)))
            # The row may keep its queued launch's start; the loop stamps the record's later.
            and 0 < began <= started <= finished == ended <= now)


def _record(directory, child, found, top):
    """What the child's run.json holds, or None unless it is one regular file of one name, still
    in place unchanged once read, as are its folder (`found`) and the runs folder (`top`)."""
    fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)    # no writer: `record._write_lock`
    # A handle that opens nothing: opening a pipe already wakes its writer.
    with _opened("run.json", directory, os.O_PATH | os.O_NOFOLLOW) as (pinned, before):
        if not (stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and before.st_size <= _RECORD_BYTES):
            return None
        with _opened(f"/proc/self/fd/{pinned}", flags=os.O_RDONLY | os.O_NONBLOCK) as (fd, _):
            text = os.read(fd, before.st_size)
    # From the record up, so a folder exchanged for a link back meanwhile is still to be looked at.
    path = config.RUNS / child / "run.json"
    if (_version(os.lstat(path)) == _version(before)
            and os.path.samestat(os.lstat(path.parent), found)
            and os.path.samestat(os.lstat(config.RUNS), top) and retention.safe(config.RUNS)):
        return json.loads(text, object_pairs_hook=_once)


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _once(pairs):
    """An object of the record holding each key once: a repeated one has no one value."""
    if len(found := dict(pairs)) < len(pairs):
        raise ValueError("a key recorded twice")
    return found


def _named(key, child):
    try:
        return bool(re.fullmatch("[0-9a-f]{64}", key)
                    and re.fullmatch(f"[0-9]{{8}}-[0-9]{{4}}-maintain-{key}", child)
                    and datetime.strptime(child[:13], "%Y%m%d-%H%M"))
    except (TypeError, ValueError):
        return False


def _staged(directory, name):
    """Whether `name` is of its staged kind, readable, and holds what the launch put in it."""
    kind, full = _STAGED[name]
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if stat.S_IFMT(info.st_mode) != kind:
        return False
    if kind == stat.S_IFDIR:
        with _opened(name, directory) as (inner, _):
            return bool(os.listdir(inner)) == full
    return (bool(info.st_size) == full and info.st_nlink == 1
            and os.access(name, os.R_OK, dir_fd=directory, follow_symlinks=False))


@contextmanager
def _opened(name, at=None, flags=os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW):
    """Its descriptor and status: by default a directory's, refusing a link and anything else."""
    fd = os.open(name, flags, dir_fd=at)
    try:
        yield fd, os.fstat(fd)
    finally:
        os.close(fd)
