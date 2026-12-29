"""Work in progress for displays. A scope hides publication, overlap and cleanup from its
caller. Each has its own file under the run, visible whole and current only while its writer
holds the lock, so even a killed process leaves no work showing."""

from contextlib import contextmanager, suppress
import fcntl
import json
import os
from pathlib import Path
import tempfile
import time
from typing import NamedTuple

from . import config, record


class Work(NamedTuple):
    kind: str
    started_at: float
    identity: dict


_FOLDER = ".activity"
_LIMIT = 4096


@contextmanager
def scope(run_dir, kind, **identity):
    """Report one operation for the duration of the block, best effort on either side of it."""
    fd = None
    try:
        with suppress(OSError, ValueError, TypeError, RecursionError, OverflowError):
            data = json.dumps(Work(kind, time.time(), identity), allow_nan=False).encode()
            folder = Path(run_dir) / _FOLDER
            if len(data) <= _LIMIT and not folder.is_symlink():
                folder.mkdir(mode=0o700, exist_ok=True)
                fd, path = tempfile.mkstemp(dir=folder)
                if os.write(fd, data) == len(data):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    os.rename(path, path + ".json")
                    path += ".json"
        yield
    finally:
        if fd is not None:
            with suppress(OSError):
                os.close(fd)
            with suppress(OSError):
                os.unlink(path)


def _read(path):
    # Shared locks keep two readers of a stale file from mistaking one another for the writer.
    with config.open_regular(path, nofollow=True) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            data = file.read(_LIMIT + 1)
    if len(data) > _LIMIT or not isinstance(row := json.loads(data), list):
        return
    work = Work(*row)
    if (isinstance(work.kind, str) and work.kind.strip() and isinstance(work.identity, dict)
            and record.finite_number(work.started_at) and work.started_at >= 0):
        return work


def current(run_dir):
    """The scopes on this run, across processes."""
    found = []
    with suppress(OSError, ValueError):
        folder = Path(run_dir) / _FOLDER
        if not folder.is_symlink():
            for path in folder.glob("*.json"):
                with suppress(OSError, ValueError, RecursionError, TypeError):
                    if work := _read(path):
                        found.append(work)
    return found
