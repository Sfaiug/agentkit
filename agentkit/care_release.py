"""How a maintenance request ended, in `care_claim.reserve`'s prior endings, if it did.

"unused" refunds it: an interrupted launch left only its staging, no record and no history row, so
nothing can start its child.  "complete" frees its repository and keeps its key spent: the child's
record and history row agree it was not needed or merged.  Any other ending, or anything this
cannot tell, keeps the request.
"""

from contextlib import ExitStack, contextmanager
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
    reads, and leaves `db` never to wait on a busy history.
    """
    # Its every folder is looked at before any is entered: a link may lead anywhere, even a mount
    # that never answers, while the caller holds the watcher's lock.
    if not _named(key, child) or db.in_transaction or not retention.safe(config.RUNS):
        return None
    try:
        db.execute("PRAGMA busy_timeout=0")
        with _reached(config.RUNS) as runs, _opened(child, runs) as (directory, found):
            if not _private(runs):
                return None
            if _row(db, child):
                return "complete" if _delivered(db, key, child, now, runs, directory) else None
            return "unused" if (
                now - gc.RUN_DIR_AGE <= found.st_mtime <= now
                and record.unwritten(directory) == _STAGED.keys()
                and all(_staged(directory, name) for name in _STAGED)) else None
    except (OSError, RecursionError, ValueError, sqlite3.Error):
        return None


def _delivered(db, key, child, now, runs, directory):
    """Whether `child`'s record and history row tell, at one moment, the same delivery of `key`."""
    path = config.RUNS / child / "run.json"
    if any(os.lstat(ours).st_uid != os.getuid() for ours in (path.parent, path)):
        return False
    fcntl.flock(directory, fcntl.LOCK_SH | fcntl.LOCK_NB)    # no writer: `record._write_lock`
    # A handle that opens nothing: opening a pipe already wakes its writer.
    with _opened("run.json", directory, os.O_PATH | os.O_NOFOLLOW) as (pinned, before):
        if not (stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                and before.st_size <= _RECORD_BYTES):
            return False
        with _opened(f"/proc/self/fd/{pinned}", flags=os.O_RDONLY | os.O_NONBLOCK) as (fd, _):
            text = os.read(fd, before.st_size)
            # The row is read between two reads of the same record, so both stood when it was.
            return (_agree(json.loads(text, object_pairs_hook=_once), _row(db, child), key, child, now)
                    and len(text) == before.st_size and os.pread(fd, len(text) + 1, 0) == text
                    and os.fstat(fd)[:stat.ST_SIZE] == before[:stat.ST_SIZE]    # nor another name
                    and _private(runs) and _at(fd, path))


def _agree(saved, row, key, child, now):
    # Neither ending is ever resumed (`transitions.needs_recovery`), whatever mark a resume left.
    if not (row and isinstance(saved, dict) and isinstance(followup := saved.get("followup"), dict)):
        return False
    (final, began, finished), started, ended = row, saved.get("started_at"), saved.get("finished_at")
    return (followup.get("care") == key and saved.get("run_id") == child
            and saved.get("state") == final
            and (final == "not_needed" or final == "pass" and saved.get("merged") is True)
            and all(map(record.finite_number, (began, started, finished, ended)))
            # The row may keep its queued launch's start; the loop stamps the record's later.
            and 0 < began <= started <= finished == ended <= now)


def _row(db, child):
    # Only an index of run_id alone, byte for byte, finds the child's one row and reads no other.
    if db.execute("SELECT name, coll FROM pragma_index_xinfo('sqlite_autoindex_runs_1') "
                  "WHERE key").fetchall() != [("run_id", "BINARY")]:
        raise sqlite3.OperationalError("runs has no index of run_id alone")
    return db.execute("SELECT final_state, started_at, finished_at FROM runs INDEXED BY "
                      "sqlite_autoindex_runs_1 WHERE run_id=? COLLATE BINARY", (child,)).fetchone()


@contextmanager
def _reached(path):
    """A handle on the folder `path`, each folder on its way entered by name through no link."""
    with ExitStack() as held:
        at = None
        for name in path.parts:
            at, _ = held.enter_context(_opened(name, at, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW))
        yield at


def _at(fd, path):
    """Whether what `fd` holds is at `path` through no link: the kernel's one answer for it and
    every folder above, so none is exchanged between two looks."""
    return os.readlink(f"/proc/self/fd/{fd}") == str(path)


def _private(runs):
    return _at(runs, config.RUNS) and not os.fstat(runs).st_mode & 0o077


def _once(pairs):
    if len(found := dict(pairs)) < len(pairs):
        raise ValueError("a key recorded twice has no one value")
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
