"""Work in progress for displays. A scope hides publication, overlap and cleanup from its
caller. Each has its own file under the run, visible whole and current only while its writer
holds the lock, so even a killed process leaves no work showing."""

from contextlib import ExitStack, contextmanager, suppress
import ctypes
import fcntl
import json
import mmap
import os
from pathlib import Path
import tempfile
import time
from typing import NamedTuple

from . import config, record, waiter


class Work(NamedTuple):
    kind: str
    started_at: float
    identity: dict


_FOLDER = ".activity"
_LIMIT = 4096


def _lock(fd, held):
    """A mapping keeps the open file description and its lock until unmap or process death,
    without spending a descriptor another command needs to launch. Python 3.11's mmap always
    duplicates the descriptor, so ask the kernel directly. No bytes need to be accessible."""
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    libc, size = ctypes.CDLL(None), ctypes.c_size_t(1)
    libc.mmap.restype = ctypes.c_void_p
    address = libc.mmap(None, size, 0, mmap.MAP_PRIVATE, fd, ctypes.c_long(0))
    if address == ctypes.c_void_p(-1).value:
        raise OSError("cannot map activity")
    pointer = ctypes.c_void_p(address)
    held.callback(libc.munmap, pointer, size)
    if libc.madvise(pointer, size, mmap.MADV_DONTFORK):
        raise OSError("cannot keep activity local to its writer")


@contextmanager
def scope(run_dir, kind, **identity):
    """Report one operation for the duration of the block, best effort on either side of it."""
    def remove():
        with suppress(OSError):
            os.unlink(path)

    def release():
        # A fork inherits the callbacks but the mapping address is free for the child's use.
        if os.getpid() == owner:
            held.close()

    owner, held = os.getpid(), ExitStack()
    try:
        try:
            data = json.dumps(Work(kind, time.time(), identity), allow_nan=False).encode()
            folder = Path(run_dir) / _FOLDER
            if len(data) <= _LIMIT and not folder.is_symlink():
                folder.mkdir(mode=0o700, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as report:
                    path = report.name
                    held.callback(remove)
                    report.write(data)
                    report.flush()
                    _lock(report.fileno(), held)
                os.rename(path, path + ".json")
                path += ".json"
        except (OSError, ValueError, TypeError, RecursionError, OverflowError, AttributeError):
            release()
        yield
    finally:
        release()


def _finite(text):
    value = float(text)
    if not record.finite_number(value):
        raise ValueError(text)
    return value


def _read(path):
    # Shared locks keep two readers of a stale file from mistaking one another for the writer.
    with config.open_regular(path, nofollow=True) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            data = file.read(_LIMIT + 1)
    if len(data) > _LIMIT:
        return
    row = json.loads(data, parse_float=_finite, parse_constant=_finite, object_pairs_hook=waiter._strict)
    if not isinstance(row, list):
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
