"""Read-only measurement of allocated file data inside one open directory on one mount.

Purpose: sum allocated bytes (st_blocks * 512) of single-link regular files across a tree
without reading file data, following symlinks, opening devices for I/O, or updating atime.
Limits: point-in-time sample with no consistency across concurrent edits and no claim of
reclaimable space; vanishing entries may be skipped. Any wrong mount (root or visited entry),
missing mount evidence, unreadable directory, failed operation, or cancellation yields None.
Memory and owned descriptors stay bounded by depth; a blocked syscall cannot be bounded. The
borrowed root descriptor stays open on every exit.
"""

from contextlib import suppress
import ctypes
import functools
import json
import os
from pathlib import Path
import stat
import time

from . import config, delivery_intervals, host, retention

# Observed live running receipts reached ~66 KiB; 1 MiB leaves ample headroom while bounding reads.
_RECEIPT_LIMIT = 1 << 20


def _never():
    return False


class _Statx(ctypes.Structure):
    # Linux UAPI struct statx: the kernel writes all 256 bytes, in native byte order.
    _fields_ = [("mask", ctypes.c_uint32), ("_to_0x10", ctypes.c_uint8 * 12),
                ("st_nlink", ctypes.c_uint32), ("_to_0x1c", ctypes.c_uint8 * 8),
                ("st_mode", ctypes.c_uint16), ("_to_0x30", ctypes.c_uint8 * 18),
                ("st_blocks", ctypes.c_uint64), ("_to_0x90", ctypes.c_uint8 * 88),
                ("mnt_id", ctypes.c_uint64), ("_to_0x100", ctypes.c_uint8 * 104)]


_AT_EMPTY_PATH = 0x1000
_STATX_FILE = 0x0001 | 0x0004 | 0x0400  # STATX_TYPE | STATX_NLINK | STATX_BLOCKS
_STATX_MNT_ID = 0x1000
_STATX_MNT_ID_UNIQUE = 0x4000


@functools.cache
def _statx():
    try:
        call = ctypes.CDLL(None).statx
    except (AttributeError, OSError, TypeError):
        return None
    call.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.POINTER(_Statx))
    call.restype = ctypes.c_int
    return call


def _mount_report(fd):
    """Keep only reports with an ordinary mount ID comparable to fdinfo's mnt_id."""
    call, out = _statx(), _Statx()
    if call is None or call(fd, b"", _AT_EMPTY_PATH, _STATX_MNT_ID | _STATX_FILE, out) != 0:
        return None
    return out if out.mask & (_STATX_MNT_ID | _STATX_MNT_ID_UNIQUE) == _STATX_MNT_ID else None


def _same_mount(fd, expected, report=None):
    actual = report.mnt_id if report is not None else retention.mount_id(fd)
    return actual is not None and not isinstance(actual, bool) and actual == expected


def _close_fd(fd):
    try:
        os.close(fd)
        return True
    except OSError:
        return False


def _close_frame(dir_fd, owned, listing):
    ok = True
    try:
        listing.close()
    except OSError:
        ok = False
    return (_close_fd(dir_fd) and ok) if owned else ok


def tree_bytes(fd, mount, cancelled):
    """Allocated bytes of single-link regular files under open directory `fd` on `mount`.

    `fd` is a borrowed, fresh, read-only directory descriptor with atime suppressed. `mount`
    is the expected `retention.mount_id`. `cancelled()` is polled at entry and each entry.
    """
    stack, total = [], 0
    try:
        if (cancelled() or isinstance(fd, bool) or not isinstance(fd, int) or fd < 0
                or mount is None or isinstance(mount, bool)
                or not hasattr(os, "O_PATH") or not hasattr(os, "O_NOFOLLOW")):
            return None
        path_flags, dir_flags = os.O_PATH | os.O_NOFOLLOW, retention.read_flags(directory=True)
        if not stat.S_ISDIR(os.fstat(fd).st_mode) or not _same_mount(fd, mount, _mount_report(fd)):
            return None
        stack.append((fd, False, os.scandir(fd)))
        while stack:
            if cancelled():
                return None
            dir_fd, _owned, listing = stack[-1]
            entry = next(listing, None)
            if entry is None:
                if not _close_frame(*stack.pop()):
                    return None
                continue
            try:
                # O_PATH | O_NOFOLLOW inspects every entry (including symlinks, FIFOs,
                # devices, and same-device file bind mounts) without I/O, link follow, or atime.
                entry_fd = os.open(entry.name, path_flags, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            child_fd, pushed = None, False
            try:
                try:
                    info = _mount_report(entry_fd)
                    if not _same_mount(entry_fd, mount, info):
                        return None
                    if info is None or info.mask & _STATX_FILE != _STATX_FILE:
                        info = os.fstat(entry_fd)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        blocks = getattr(info, "st_blocks", None)
                        # statx exposes unsigned bits for fstat's signed block count.
                        if blocks is None or not 0 <= blocks < 1 << 63:
                            return None
                        total += blocks * 512
                    elif stat.S_ISDIR(info.st_mode):
                        try:
                            # Reopen "." via the checked O_PATH fd so renaming entry.name
                            # cannot redirect descent.
                            child_fd = os.open(".", dir_flags, dir_fd=entry_fd)
                        except FileNotFoundError:
                            continue
                finally:
                    os.close(entry_fd)
                if child_fd is not None:
                    if not _same_mount(child_fd, mount, _mount_report(child_fd)):
                        return None
                    stack.append((child_fd, True, os.scandir(child_fd)))
                    pushed = True
            finally:
                if child_fd is not None and not pushed:
                    _close_fd(child_fd)
        return total
    except (OSError, ValueError):
        return None
    finally:
        while stack:
            _close_frame(*stack.pop())


def _abs_path(value):
    raw = os.fspath(value) if isinstance(value, (str, os.PathLike)) else None
    if not isinstance(raw, str) or not raw or "\0" in raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() and path.parts[:1] == ("/",) and ".." not in path.parts else None


def _walk_dir(parts, final_flags, *, start_fd=None, mount=None):
    # O_PATH traverses ancestors without following symlinks, updating atime, or needing ownership.
    path_flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd, owned = (os.open("/", path_flags), True) if start_fd is None else (start_fd, False)
    try:
        for i, part in enumerate(parts):
            nxt = os.open(part, final_flags if i == len(parts) - 1 else path_flags, dir_fd=fd)
            if owned and not _close_fd(fd):
                _close_fd(nxt)
                return None
            fd, owned = nxt, True
            if mount is not None and not _same_mount(fd, mount):
                _close_fd(fd)
                return None
        return fd
    except BaseException:
        if owned:
            _close_fd(fd)
        raise


def _read_receipt(run_fd, mount, cancelled):
    # Inspect via O_PATH first so non-regular, foreign, or wrong-mount entries are never opened for I/O.
    path_fd, fd, euid = os.open("run.json", os.O_PATH | os.O_NOFOLLOW, dir_fd=run_fd), -1, os.geteuid()
    try:
        info = os.fstat(path_fd)
        if (not _same_mount(path_fd, mount) or not stat.S_ISREG(info.st_mode)
                or info.st_uid != euid or not 0 <= info.st_size <= _RECEIPT_LIMIT):
            return None
        # Reopen the checked O_PATH inode through /proc/self/fd so a rename cannot swap it.
        flags = (retention.read_flags() & ~os.O_NOFOLLOW) | os.O_NONBLOCK | getattr(os, "O_NOCTTY", 0)
        fd = os.open(f"/proc/self/fd/{path_fd}", flags)
    finally:
        closed_path = _close_fd(path_fd)
    if not closed_path:
        _close_fd(fd)
        return None
    try:
        chunks, total = [], 0
        while not cancelled():
            if not (chunk := os.read(fd, min(65536, _RECEIPT_LIMIT + 1 - total))):
                break
            if (total := total + len(chunk)) > _RECEIPT_LIMIT:
                return None
            chunks.append(chunk)
        else:
            return None
    finally:
        closed_read = _close_fd(fd)
    # Reject non-JSON NaN/Infinity tokens at parse time.
    data = json.loads(b"".join(chunks).decode("utf-8"), parse_constant=int) if closed_read else None
    return data if isinstance(data, dict) else None


def _identity_pair(value):
    if not isinstance(value, dict):
        return None
    boot, ticks = value.get("boot"), value.get("ticks")
    return (boot, ticks) if isinstance(boot, str) and boot.strip() and type(ticks) is int and ticks >= 0 else None


def _valid_receipt(data, run_id, wt_path):
    pid, expected_wt = os.getpid(), str(wt_path)
    if (not isinstance(data, dict) or data.get("run_id") != run_id or data.get("state") != "running"
            or type(data.get("pid")) is not int or data["pid"] != pid or data.get("worktree") != expected_wt):
        return False
    repo = data.get("repo")
    # Collapse leading slashes too: Linux treats //path and /path identically, while normpath keeps //.
    if isinstance(repo, str) and repo.startswith("/") and os.path.normpath("/" + repo.lstrip("/")) == expected_wt:
        return False
    if any(flag in data and data[flag] is not False for flag in ("slot_waiting", "launch_pending", "scratch")):
        return False
    if "process_identity" in data:
        saved = _identity_pair(data["process_identity"])
        return saved is not None and _identity_pair(host.process_identity(pid)) == saved
    return True


def sample(run_id, *, cancelled=_never):
    """Allocated (run_bytes, checkout_bytes) for this process's own `runs/<id>` and `wt/<id>`.

    Confirms ownership from `run.json` in the standard AK home without following symlinks,
    updating atime, reading tree file data, or crossing mounts beneath `config.HOME`.
    """
    home_fd = run_fd = wt_fd = None
    stopped = False
    def check_cancelled():
        nonlocal stopped
        stopped = stopped or bool(cancelled())
        return stopped
    try:
        if (not callable(cancelled) or check_cancelled() or not delivery_intervals._run_id(run_id)
                or not all(hasattr(os, f) for f in ("O_PATH", "O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK"))
                or (home := _abs_path(config.HOME)) is None
                or _abs_path(config.RUNS) != home / "runs" or _abs_path(config.WT) != home / "wt"):
            return None
        dir_flags = retention.read_flags(directory=True)
        if ((home_fd := _walk_dir(home.parts[1:], os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)) is None
                or (mount := retention.mount_id(home_fd)) is None or isinstance(mount, bool)):
            return None
        run_fd = _walk_dir(("runs", run_id), dir_flags, start_fd=home_fd, mount=mount)
        if (run_fd is None or not _valid_receipt(_read_receipt(run_fd, mount, check_cancelled), run_id, home / "wt" / run_id)
                or check_cancelled()):
            return None
        wt_fd = _walk_dir(("wt", run_id), dir_flags, start_fd=home_fd, mount=mount)
        ok, home_fd = _close_fd(home_fd), None
        if not ok or wt_fd is None:
            return None
        run_bytes, ok, run_fd = tree_bytes(run_fd, mount, check_cancelled), _close_fd(run_fd), None
        if not ok or run_bytes is None:
            return None
        wt_bytes, ok, wt_fd = tree_bytes(wt_fd, mount, check_cancelled), _close_fd(wt_fd), None
        return (run_bytes, wt_bytes) if ok and wt_bytes is not None and not check_cancelled() else None
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    finally:
        for fd in (wt_fd, run_fd, home_fd):
            if fd is not None:
                _close_fd(fd)


class SampledPeak:
    def __init__(self):
        self.peak = None
        self.usable = self.missed = 0

    def observe(self, run_id, stopped):
        with suppress(Exception):
            # One percent of the normal 30s period and half the 2s shutdown join.
            cpu = time.thread_time() + 0.3
            wall = time.monotonic() + 1

            def cancelled():
                return stopped() or time.thread_time() >= cpu or time.monotonic() >= wall

            pair = sample(run_id, cancelled=cancelled)
            if pair is not None and not cancelled():
                if self.peak is None or sum(pair) > sum(self.peak):
                    self.peak = pair
                self.usable += 1
                return
        self.missed += 1

    def log(self, log):
        if self.peak is None:
            return
        with suppress(Exception):
            run, checkout = self.peak
            getattr(log, "file_only", log)(
                f"disk allocation (sampled peak, bytes): run={run} checkout={checkout} "
                f"total={run + checkout} usable={self.usable} missed={self.missed}")
