"""Work in progress for displays. A scope hides publication, overlap and cleanup from its
caller. Each has its own file under the run, visible whole and current only while its writer
holds the lock or its live mapping, so even a killed process leaves no work showing."""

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
# One page past the largest report so a normal read-only mmap of a leftover report after
# failed unlink never matches the scope's VMA range in /proc/<pid>/map_files.
_SPAN = ((_LIMIT - 1) // mmap.PAGESIZE + 2) * mmap.PAGESIZE
_MAX_PID = 1 << 22    # Linux PID_MAX_LIMIT


def _lock(fd, held):
    """A mapping keeps the open file description and its lock until unmap or process death,
    without spending a descriptor another command needs to launch. Python 3.11's mmap always
    duplicates the descriptor, so ask the kernel directly. No bytes need to be accessible."""
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    libc, size = ctypes.CDLL(None), ctypes.c_size_t(_SPAN)
    libc.mmap.restype = ctypes.c_void_p
    address = libc.mmap(None, size, 0, mmap.MAP_PRIVATE, fd, ctypes.c_long(0))
    if not address or address == ctypes.c_void_p(-1).value:
        raise OSError("cannot map activity")
    pointer = ctypes.c_void_p(address)
    held.callback(libc.munmap, pointer, size)
    if libc.madvise(pointer, size, mmap.MADV_DONTFORK):
        raise OSError("cannot keep activity local to its writer")
    return address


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
            work = Work(kind, time.time(), identity)
            base = json.dumps(work, allow_nan=False).encode()
            folder = Path(run_dir) / _FOLDER
            if len(base) < _LIMIT and not folder.is_symlink():
                folder.mkdir(mode=0o700, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as report:
                    path = report.name
                    held.callback(remove)
                    address = _lock(report.fileno(), held)
                    data = json.dumps((*work, owner, address), allow_nan=False).encode()
                    if len(data) > _LIMIT:
                        raise ValueError("activity too large")
                    report.write(data)
                    report.flush()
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


def _mapping(row):
    if len(row) != 5:
        return None
    pid, address = row[3], row[4]
    if (type(pid) is int and 0 < pid <= _MAX_PID and type(address) is int
            and 0 < address <= (1 << 64) - _SPAN and address % mmap.PAGESIZE == 0):
        return pid, address
    return None


def _mapped(path, pid, address):
    """On overlayfs the mapping holds the backing file, so flock drops when the descriptor
    closes. Confirm the writer's exact span still maps this file without scanning processes."""
    if not path or not path.endswith(".json"):
        return False
    try:
        target = os.readlink(f"/proc/{pid}/map_files/{address:x}-{address + _SPAN:x}")
    except OSError:
        return False
    return target == path


def _read(path):
    # Shared locks keep two readers of a stale file from mistaking one another for the writer.
    with config.open_regular(path, nofollow=True) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            locked = False
        except BlockingIOError:
            locked = True
        data = file.read(_LIMIT + 1)
        if not data or len(data) > _LIMIT:
            return
        resolved = None if locked else os.readlink(f"/proc/self/fd/{file.fileno()}")
    row = json.loads(data, parse_float=_finite, parse_constant=_finite, object_pairs_hook=waiter._strict)
    if not isinstance(row, list) or len(row) not in (3, 5):
        return
    mapping = _mapping(row)
    if len(row) == 5 and mapping is None:
        return
    work = Work(*row[:3])
    if not (isinstance(work.kind, str) and work.kind.strip() and isinstance(work.identity, dict)
            and record.finite_number(work.started_at) and work.started_at >= 0):
        return
    if not locked and (mapping is None or not _mapped(resolved, *mapping)):
        return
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
