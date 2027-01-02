"""Hide the working-file estimate, destination space readings and wait for a private review copy."""

import os
import stat
import time
from contextlib import contextmanager, suppress

from . import host, record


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


def _available(parent):
    with suppress(*UNAVAILABLE):
        disk = host.disk_use(parent)
        if disk is not None and 0 <= disk[0] <= disk[1] < float("inf"):
            return int((disk[1] - disk[0]) * 1024**2)
    # The destination may be unreadable while a backing volume still sets a known limit.
    with suppress(*UNAVAILABLE):
        free = host.backing_free_mb()
        if free is not None:
            return int(free * 1024**2)


def _shortfall(source, parent, inputs):
    free = _available(parent)
    if free is None:
        return
    unit = 1
    with suppress(*UNAVAILABLE):
        fragment = os.statvfs(parent).f_frsize
        if isinstance(fragment, int) and fragment > 0:
            unit = fragment
    needed = _bytes(source, inputs, unit)
    if needed > free:
        return needed, free


@contextmanager
def for_copy(source, parent, inputs, log):
    if short := _shortfall(source, parent, inputs):
        from . import turns     # turns imports gitcall
        needed, free = short
        with suppress(OSError):
            log(f"waiting for disk space for the review copy: need {needed} bytes, {free} bytes free")
        run_dir = parent.parent
        with turns.waiting(run_dir, "review space") as mark:
            while short:
                record.stop_check(run_dir)
                mark(POLL)
                time.sleep(POLL)
                short = _shortfall(source, parent, inputs)
        record.stop_check(run_dir)
    yield
