"""Hide the working-file estimate, destination space readings, reservation and wait for a private
review copy.

Each copy under way holds a claim: an empty file in `config.STATE / "review-space"` named for its
device and bytes, locked until the copy ends. The kernel drops that lock however the copy ended, so
an unlocked claim is over and the next decision deletes it."""

import fcntl
import os
import re
import stat
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress

from . import config, host, record


POLL = 10    # seconds between scans while the copy won't fit
UNAVAILABLE = OSError, AttributeError, NotImplementedError, TypeError, OverflowError


def _bytes(source, inputs, unit):
    # Keep the known subtotal when a live suite removes an entry or a directory can't be read.
    total = 0
    with suppress(OSError), inputs(source) as entries:
        for entry in entries:
            with suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    total += _bytes(entry.path, inputs, unit)
                elif stat.S_ISREG(info.st_mode):
                    # copy2 can fill sparse holes and gives each hard link its own allocation.
                    total += (info.st_size + unit - 1) // unit * unit
    return total


def _claimed(folder, device):
    # Only under the decision lock, where no claim is made or deleted by anyone else.
    beside = total = 0
    for path in folder.iterdir():
        if claim := re.fullmatch(r"(-?\d+)-(\d+)-\w+", path.name):
            with path.open("rb") as file:
                try:
                    fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    path.unlink()
                except BlockingIOError:
                    total += int(claim[2])
                    beside += int(claim[2]) if int(claim[1]) == device else 0
    return beside, total


def _available(parent, beside, total):
    rooms = []
    with suppress(*UNAVAILABLE):
        disk = host.disk_use(parent)
        if disk is not None and 0 <= disk[0] <= disk[1] < float("inf"):
            rooms.append(int((disk[1] - disk[0]) * 1024**2) - beside)
    # Copies on every device can fill a backing volume. It still sets a known limit where the
    # destination is unreadable.
    with suppress(*UNAVAILABLE):
        free = host.backing_free_mb()
        if free is not None:
            rooms.append(int(free * 1024**2) - total)
    if rooms:
        return max(0, min(rooms))


def _shortfall(held, source, parent, inputs):
    """Claim the copy's bytes until `held` ends, or return them and the room that is too small."""
    unit = 1
    with suppress(*UNAVAILABLE):
        fragment = os.statvfs(parent).f_frsize
        if isinstance(fragment, int) and fragment > 0:
            unit = fragment
    needed = _bytes(source, inputs, unit)
    folder = config.STATE / "review-space"
    try:
        with config.seat_file_lock(folder.with_suffix(".lock")):
            folder.mkdir(mode=0o700, exist_ok=True)
            device = os.stat(parent).st_dev
            # Claims first: a copy that ends between the two readings counts twice, never not at all.
            claimed = _claimed(folder, device)
            free = _available(parent, *claimed)
            if free is not None and needed > free:
                return needed, free
            fd, _ = tempfile.mkstemp(prefix=f"{device}-{needed}-", dir=folder)
            held.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            # A process forked meanwhile shares the lock, so closing alone could leave it held.
            held.callback(fcntl.flock, fd, fcntl.LOCK_UN)
    except OSError as exc:
        from .gc import SPACE_ERRNOS     # gc imports gitcall
        if exc.errno in SPACE_ERRNOS:    # no room even for the claim
            return needed, 0
        raise config.Error(f"could not reserve disk space for the review copy: {exc}") from exc


@contextmanager
def for_copy(source, parent, inputs, log):
    with ExitStack() as held:
        if short := _shortfall(held, source, parent, inputs):
            from . import turns     # turns imports gitcall
            needed, free = short
            with suppress(OSError):
                log(f"waiting for disk space for the review copy: need {needed} bytes, "
                    f"{free} bytes free beside other copies")
            run_dir = parent.parent
            with turns.waiting(run_dir, "review space") as mark:
                while short:
                    record.stop_check(run_dir)
                    mark(POLL)
                    time.sleep(POLL)
                    short = _shortfall(held, source, parent, inputs)
            record.stop_check(run_dir)
        yield
