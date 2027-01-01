"""Work in progress for displays. A scope hides publication, overlap and cleanup from its
caller. Each has its own file under the run, visible whole and current only while its writer
holds the lock or its live mapping, so even a killed process leaves no work showing."""

from contextlib import ExitStack, contextmanager, suppress
import ctypes
import errno
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import threading
import time
from typing import NamedTuple

from . import config, host, record, retention, waiter


class Work(NamedTuple):
    kind: str
    started_at: float
    identity: dict


_PREFIX = "tmp-activity-"
REPORT = re.compile(_PREFIX + r"([1-9][0-9]{0,6})-([0-9]{1,20})-[0-9a-f]{16}")
_FIXED = 4096
_LIMIT = 1 << 20    # a progress report can hold a whole pool's concurrent commands
_MAX_PID = 1 << 22    # Linux PID_MAX_LIMIT
# Iterating shared details can raise RuntimeError if a dictionary changes size.
_ERRORS = (OSError, ValueError, TypeError, RuntimeError, OverflowError, AttributeError, MemoryError,
           ctypes.ArgumentError)
_CLEAR = bytes(4)
_PROGRESS = ".progress.json"
_PUBLISHED = ("report.json", "report" + _PROGRESS)
_DIGEST = hashlib.sha256().digest_size
_PAYLOAD = _LIMIT - _DIGEST - len(_CLEAR)


# One page past the largest report so a normal read-only mmap of a leftover report after
# failed unlink never matches the scope's VMA range in /proc/<pid>/map_files.
def _span(limit):
    return ((limit - 1) // mmap.PAGESIZE + 2) * mmap.PAGESIZE


def _lock(fd, held, changing):
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return _map(fd, held, changing)


def _map(fd, held, changing=False):
    """A mapping keeps the open file description and its lock until unmap or process death,
    without spending a descriptor another command needs to launch. Python 3.11's mmap always
    duplicates the descriptor, so ask the kernel directly."""
    libc, size = ctypes.CDLL(None), ctypes.c_size_t(_span(_LIMIT if changing else _FIXED))
    libc.mmap.restype = ctypes.c_void_p
    prot, flags = (mmap.PROT_WRITE, mmap.MAP_SHARED) if changing else (0, mmap.MAP_PRIVATE)
    address = libc.mmap(None, size, prot, flags, fd, ctypes.c_long(0))
    if not address or address == ctypes.c_void_p(-1).value:
        raise OSError("cannot map activity")
    owner, pointer = os.getpid(), ctypes.c_void_p(address)

    @held.callback
    def unmap():
        # Even cleanup can fork. The child may already be reusing this address.
        if os.getpid() == owner:
            libc.munmap(pointer, size)

    if libc.madvise(pointer, size, mmap.MADV_DONTFORK):
        raise OSError("cannot keep activity local to its writer")
    return address, libc


def scope(run_dir, kind, **identity):
    """Report one operation for the duration of the block, best effort on either side of it."""
    return _report(run_dir, kind, identity, changing=False)


def progress(run_dir, kind, *, clear_on_error=True, **identity):
    """Prepare a report. show(**fields) replaces the current attempt and show() clears it.
    A reader that independently invalidates old attempts can skip clearing failed updates."""
    return _report(run_dir, kind, identity, changing=True, clear_on_error=clear_on_error)


class _IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("size", ctypes.c_size_t)]


def _copy(write, address, data):
    # Ask the kernel to copy into our own mapping. A direct store (even of one byte)
    # could kill the command with SIGBUS if storage failed or the file was truncated.
    src = _IOVec(ctypes.cast(data, ctypes.c_void_p), len(data))
    dst = _IOVec(address, len(data))
    if write(os.getpid(), ctypes.byref(src), 1, ctypes.byref(dst), 1, 0) != len(data):
        raise OSError("cannot update activity")


def _encode(row, *, changing=False):
    limit = _PAYLOAD if changing else _FIXED
    # Stopping early leaves the encoder's circular reference table holding the
    # entire input until GC. The byte and recursion limits already reject cycles.
    data = bytearray()
    for chunk in json.JSONEncoder(allow_nan=False, check_circular=False).iterencode(row):
        if len(data) + len(chunk) > limit:
            raise ValueError("activity too large")
        data.extend(chunk.encode("ascii"))
    return _frame(data) if changing else data


def _frame(data):
    # Reserve the space once but only copy the current snapshot. Its digest
    # rejects a read racing a replacement, even one of a different length.
    return len(data).to_bytes(len(_CLEAR), "little") + hashlib.sha256(data).digest() + data


def _retired(folder, name):
    # One private name per report, recoverable by GC if killed during unlink.
    return f".{folder}.{name}"


def _move(fd, source, target, *, restoring=False):
    try:
        return retention.rename_noreplace(fd, source, target)
    except AttributeError:    # libc without renameat2
        pass
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise

    # Hard links keep a second restore safe. Directories cannot be linked, so
    # check for an occupied name first and let rename refuse a nonempty one.
    if restoring and not stat.S_ISDIR(os.lstat(source, dir_fd=fd).st_mode):
        os.link(source, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(source, dir_fd=fd)
        return
    try:
        os.lstat(target, dir_fd=fd)
    except FileNotFoundError:
        return os.replace(source, target, src_dir_fd=fd, dst_dir_fd=fd)
    raise FileExistsError(target)


def _remove_entry(fd, name, private, expected, remove):
    try:
        current = os.lstat(name, dir_fd=fd)
    except FileNotFoundError:
        return False
    if not os.path.samestat(current, expected):
        return False

    # A restore can take the public name even after lstat. Only remove the entry
    # we actually moved, leaving the public name free for the next restore.
    removed = False
    try:
        _move(fd, name, private)
        claimed = os.lstat(private, dir_fd=fd)
        if not os.path.samestat(claimed, expected):
            return False
        if name in _PUBLISHED and not claimed.st_size:    # mid-restore
            return False
        remove(private, dir_fd=fd)
        removed = True
        return True
    finally:
        if not removed:    # a stop can arrive as the claim returns
            with suppress(*_ERRORS):    # a second restore wins, and a stop must survive
                _move(fd, private, name, restoring=True)
        # A duplicate can keep the lock after unmap. Hide only our own leftover
        # report, without writing through hard links or needing another descriptor.
        if not removed and name in _PUBLISHED:
            with suppress(*_ERRORS):
                if os.path.samestat(os.lstat(name, dir_fd=fd), expected):
                    os.mknod("report", 0o600, dir_fd=fd)


def _remove_own(folder, directory, names, payload):
    fd = os.open(folder, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(opened, directory):
            return
        if opened.st_mode & 0o700 != 0o700:
            os.chmod(f"/proc/self/fd/{fd}", 0o700)
        if names and not any(_remove_entry(fd, name, _retired(folder.name, name), payload, os.unlink)
                             for name in names):
            return
        if not os.path.samestat(folder.lstat(), opened):
            return
        # Avoid moving other files even briefly. With only one descriptor the
        # kernel still checks for an empty directory at rmdir.
        try:
            with os.scandir(f"/proc/self/fd/{fd}") as entries:
                if next(entries, None) is not None:
                    return
        except OSError as exc:
            if exc.errno != errno.EMFILE:
                raise
        # If mapping failed, only this handle prevents reuse of the inode.
        # Reach the parent through it and keep the writer's mark across a SIGKILL.
        private = folder.name.rpartition("-")[0] + "-" + secrets.token_hex(8)
        _remove_entry(fd, "../" + folder.name, "../" + private, opened, os.rmdir)
    finally:
        with suppress(*_ERRORS):    # a close error must not replace a stop
            os.close(fd)


@contextmanager
def _report(run_dir, kind, identity, changing, clear_on_error=True):
    owner, held = os.getpid(), ExitStack()
    guard, cleanup = threading.Lock(), threading.RLock()
    folder = directory = payload = address = None
    names = []    # those our file may have now

    def release():
        nonlocal folder, address
        if os.getpid() != owner:
            return
        with guard:
            address = None
        # Exit waits for another thread's cleanup, but shutdown can reenter on this thread.
        with cleanup, suppress(*_ERRORS):
            mine, folder = folder, None
            if mine is None:
                return
            # Keep both inodes pinned through cleanup.
            with held:
                _remove_own(mine, directory, names, payload)

    def bind(name, **fields):
        """Bind a one-shot update before launch. The pipe reader only supplies one small array."""
        if os.getpid() != owner or address is None:
            return
        # The first key precedes all caller data. Only its value changes.
        work = Work(base.kind, time.time(), {name: [], **fields, **base.identity})
        key = json.dumps(name).encode("ascii") + b": "
        prefix, suffix = _encode((*work, owner, address)).split(key + b"[]", 1)
        prefix += key

        def stamp(values):
            if os.getpid() != owner:
                return
            data = _frame(prefix + json.dumps(values, allow_nan=False).encode("ascii") + suffix)
            # A failed copy can leave the wait intact. Cleanup belongs to scope
            # exit, never to the reader draining a running command's output.
            if os.getpid() == owner and len(data) <= _FIXED:
                with guard:
                    if address is not None:
                        _copy(write, address, data)
        return stamp

    def show(**fields):
        nonlocal address
        if os.getpid() != owner or address is None:
            return
        data = _CLEAR
        if fields:
            try:
                work = Work(base.kind, time.time(), fields | base.identity)
                data = _encode((*work, owner, address), changing=True)
            except _ERRORS:
                if not clear_on_error:
                    return
        # An iterator can fork during encoding. The child can reuse the address
        # and inherit a guard held by a thread that no longer exists there.
        if os.getpid() != owner:
            return
        with guard:
            if address is None:    # the scope exited during encoding
                return
            with suppress(*_ERRORS):
                _copy(write, address, data)
                return
            if fields and not clear_on_error:
                return
            # A failed copy may have left the previous attempt intact.
            try:
                _copy(write, address, _CLEAR)
                return
            except _ERRORS:
                address = None
        release()

    try:
        try:
            # Snapshot caller-owned values once, before acquiring the mapping.
            data = _encode(Work(kind, 0 if changing else time.time(), identity))
            base = Work(*json.loads(data, object_pairs_hook=waiter._strict))
            if os.getpid() == owner:
                # The name is the mark, from mkdir through rmdir, even across a SIGKILL.
                proc = host.proc_stat(owner)
                ticks = proc.start if proc else 0
                new = Path(run_dir) / f"{_PREFIX}{owner}-{ticks}-{secrets.token_hex(8)}"
                new.mkdir(mode=0o700)
                folder = new
                directory = folder.lstat()
                # The mapping follows a renamed report. Map an unnamed file too so
                # the original directory's inode cannot be reused after a move.
                with tempfile.TemporaryFile(dir=folder) as pin:
                    _map(pin.fileno(), held)
                path = folder / "report"
                # Unbuffered, so a failed write raises here and not in close.
                report = path.open("x+b", buffering=0)
                try:
                    try:
                        payload = os.fstat(report.fileno())
                        names.append(path.name)
                        address, libc = _lock(report.fileno(), held, changing)
                    except BaseException:
                        release()    # without a mapping only the open file pins its inode
                        raise
                    if changing:
                        write = libc.process_vm_writev
                        report.truncate(_LIMIT)
                        _copy(write, address, _CLEAR)
                    else:
                        data = _encode((*base, owner, address))
                        if report.write(data) != len(data):
                            raise OSError("cannot write activity")
                except BaseException:
                    with suppress(*_ERRORS):    # a close error must not replace a stop
                        report.close()
                    raise
                report.close()    # a delayed write error prevents publication
                published = path.with_suffix(_PROGRESS if changing else ".json")
                names.append(published.name)    # a stop can arrive as the rename returns
                path.rename(published)
                names.remove(path.name)
        except _ERRORS:
            release()
        del kind, identity    # don't retain discarded inputs in the suspended generator
        show.bind = bind
        yield show if changing else None
    finally:
        release()


def _finite(text):
    value = float(text)
    if not record.finite_number(value):
        raise ValueError(text)
    return value


def _mapping(row, span):
    if len(row) != 5:
        return None
    pid, address = row[3], row[4]
    if (type(pid) is int and 0 < pid <= _MAX_PID and type(address) is int
            and 0 < address <= (1 << 64) - span and address % mmap.PAGESIZE == 0):
        return pid, address, span
    return None


def _mapped(path, pid, address, span):
    """On overlayfs the mapping holds the backing file, so flock drops when the descriptor
    closes. Confirm the writer's exact span still maps this file without scanning processes."""
    if not path or not path.endswith(".json"):
        return False
    try:
        target = os.readlink(f"/proc/{pid}/map_files/{address:x}-{address + span:x}")
    except OSError:
        return False
    return target == path


def _snapshot(file, limit):
    previous = None
    while True:
        # A pinned checker can still be writing fixed-size, padded snapshots.
        size = (_FIXED - _DIGEST if limit == _FIXED
                else int.from_bytes(file.read(len(_CLEAR)), "little"))
        if not 0 < size <= _PAYLOAD:
            return
        digest, data = file.read(_DIGEST), file.read(size)
        if len(data) == size and digest == hashlib.sha256(data).digest():
            return data
        # Retry across replacements, but never wait on a broken snapshot.
        if digest == previous:
            return
        previous = digest
        file.seek(0, os.SEEK_END)
        file.seek(0)


def _read(path, match=None):
    # Shared locks keep two readers of a stale file from mistaking one another for the writer.
    with config.open_regular(path, nofollow=True) as file:
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            locked = False
        except BlockingIOError:
            locked = True
        limit = _FIXED
        if path.name.endswith(_PROGRESS):
            limit = os.fstat(file.fileno()).st_size
            if limit not in (_FIXED, _LIMIT):
                return
            data = _snapshot(file, limit)
        else:
            data = file.read(limit + 1)
        if not data or len(data) > limit:
            return
        resolved = None if locked else os.readlink(f"/proc/self/fd/{file.fileno()}")
    row = json.loads(data, parse_float=_finite, parse_constant=_finite, object_pairs_hook=waiter._strict)
    if not isinstance(row, list) or len(row) not in (3, 5):
        return
    mapping = _mapping(row, _span(limit))
    if len(row) == 5 and mapping is None:
        return
    work = Work(*row[:3])
    if not (isinstance(work.kind, str) and work.kind.strip() and isinstance(work.identity, dict)
            and record.finite_number(work.started_at) and work.started_at >= 0):
        return
    # Check writer liveness after closing the report so the last descriptor is free for /proc.
    if match:
        if mapping is not None and mapping[0] != int(match.group(1)):
            return
        if not writer_alive(match):
            return
    elif mapping is not None and not _pid_alive(mapping[0]):
        return
    if not locked and (mapping is None or not _mapped(resolved, *mapping)):
        return
    return work


def report_folder(name):
    return name == ".activity" or bool(REPORT.fullmatch(name))    # older writers shared one folder


def _pid_alive(pid, ticks=0):
    if not host.alive(pid):
        return False
    proc = host.proc_stat(pid)
    return proc is None or (not proc.exited and (not ticks or proc.start == ticks))


def writer_alive(match):
    """Without birth ticks keep any living PID. A probe can be an ak watch process,
    so the run command cannot identify it."""
    return _pid_alive(*map(int, match.groups()))


def clear_report(folder, *, parent=None):
    """Only our own names, even if another file arrived or a link took the folder."""
    with record.writable_scratch(folder, parent) as fd:
        for name in ("report", *_PUBLISHED):
            for entry in (name, _retired(Path(folder).name, name)):
                with suppress(FileNotFoundError):
                    os.unlink(entry, dir_fd=fd)
        os.rmdir(folder, dir_fd=parent)


def current(run_dir):
    """The scopes on this run, across processes."""
    found = []
    with suppress(OSError, ValueError):
        for name in filter(report_folder, os.listdir(run_dir)):
            folder = Path(run_dir) / name
            if folder.is_symlink():
                continue
            match = REPORT.fullmatch(name)
            for path in folder.glob("*.json"):
                if match and (path.name not in _PUBLISHED or os.path.lexists(folder / "report")):
                    continue
                with suppress(OSError, ValueError, RecursionError, TypeError):
                    if work := _read(path, match):
                        found.append(work)
    return found
