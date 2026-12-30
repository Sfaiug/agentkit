"""Optional Linux memfd marker for the run process's current local launch attempt.

One anonymous non-inheritable descriptor stays open only while that attempt is current, so
another AK process can read its label from /proc/<pid>/fd/* without touching the launch stamp
or creating a file on disk. Closing the descriptor or exiting removes it immediately, and a
fork closes its inherited copy so it never advertises its parent's attempt. Unsupported
platforms and failures drop only this optional evidence.
"""

from contextlib import suppress
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import threading

PREFIX = "ak-launch-v1"
_FD_HEADROOM = 8    # leave descriptors for worker.limited's Popen pipe and sampler threads
_lock = threading.Lock()
_fd = None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _whole(value, *, minimum=0):
    return type(value) is int and value >= minimum


def digest(owner, stamp):
    """Deterministic compact digest binding a launch marker to its exact local identity."""
    ino, mtime_ns = stamp
    if not (isinstance(owner.run_dir, Path) and owner.run_dir.name
            and isinstance(owner.unit, Path) and owner.unit.name
            and _whole(owner.pid, minimum=1) and _whole(owner.ticks) and _whole(owner.unit_inode)
            and _whole(ino) and _whole(mtime_ns)
            and isinstance(owner.boot, str) and owner.boot.strip()
            and isinstance(owner.step, str) and owner.step
            and _finite(owner.slot_started_at) and _finite(owner.step_at)):
        raise ValueError("incomplete launch identity")
    payload = [os.fsencode(owner.run_dir).hex(), owner.pid, owner.ticks, owner.boot,
               float(owner.slot_started_at) + 0.0, owner.step, float(owner.step_at) + 0.0,
               os.fsencode(owner.unit).hex(), owner.unit_inode, ino, mtime_ns]
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    return hashlib.sha256(raw).hexdigest()[:32]


def label(observation):
    """Short namespaced memfd name retrievable by readlink alone."""
    observed_ns, first = observation.observed_ns, observation.first
    if not (_whole(observed_ns) and (type(first) is bool or (type(first) is int and first in (0, 1)))):
        raise ValueError("invalid launch observation")
    return f"{PREFIX}:{observed_ns}:{int(first)}:{digest(observation.identity, observation.stamp)}"


def _close_locked():
    global _fd
    fd, _fd = _fd, None
    if fd is not None:
        with suppress(OSError):
            os.close(fd)


def clear():
    """Close any published launch marker owned by this process."""
    with _lock:
        _close_locked()


def _has_fd_headroom():
    import resource
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY or soft < 0:
        return True
    # os.listdir opens one temporary directory fd below the soft limit.
    used = sum(1 for name in os.listdir("/proc/self/fd")
               if name.isdigit() and int(name) < soft) - 1
    return soft - used > _FD_HEADROOM


def publish(observation):
    """Publish a marker for `observation`, retiring any previous one first."""
    global _fd
    with _lock:
        _close_locked()
        create, flags = getattr(os, "memfd_create", None), getattr(os, "MFD_CLOEXEC", None)
        if (observation is None or observation.identity.pid != os.getpid()
                or sys.platform != "linux" or create is None or flags is None):
            return None
        with suppress(Exception):
            if not _has_fd_headroom():
                return None
            name = label(observation)
            fd = create(name, flags)
            if type(fd) is int and fd >= 0:
                _fd = fd
                return name
    return None


def _after_fork_child():
    global _lock
    _lock = threading.Lock()
    _close_locked()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=lambda: _lock.acquire(), after_in_parent=lambda: _lock.release(),
                        after_in_child=_after_fork_child)
