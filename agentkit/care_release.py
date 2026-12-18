"""Whether an interrupted maintenance launch left only its unused staging.

Only then may its request be refunded (`care_claim.reserve`'s prior ending "unused"): its child
wrote no record and no history row, so nothing can start it.  Any of those, or anything this
cannot tell, keeps the request.
"""

from contextlib import contextmanager
from datetime import datetime
import os
import re
import sqlite3
import stat

from . import config, gc, record, retention

# What the launch stages before its child's first record, each by its kind and whether it holds
# anything: the task, the log nobody wrote to yet and the folder its regression test goes in.
_STAGED = {"task.md": (stat.S_IFREG, True), "log.txt": (stat.S_IFREG, False),
           "regression": (stat.S_IFDIR, False)}


def classify(db, key, child, now):
    """"unused" for the staging of `key`'s maintenance `child` and nothing else, otherwise None.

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
        if db.execute("SELECT 1 FROM runs INDEXED BY sqlite_autoindex_runs_1 WHERE run_id=?",
                      (child,)).fetchall():
            return None
        with _opened(config.RUNS) as (runs, top), _opened(child, runs) as (directory, found):
            return "unused" if (
                not top.st_mode & 0o077
                and now - gc.RUN_DIR_AGE <= found.st_mtime <= now
                and record.unwritten(directory) == _STAGED.keys()
                and all(_staged(directory, name) for name in _STAGED)) else None
    except (OSError, sqlite3.Error):
        return None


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
def _opened(name, at=None):
    """A directory's descriptor and status, refusing a link and anything not a directory."""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=at)
    try:
        yield fd, os.fstat(fd)
    finally:
        os.close(fd)
