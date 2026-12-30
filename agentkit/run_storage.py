"""Read-only measurement of allocated file data inside one open directory on one mount.

Purpose: sum allocated bytes (st_blocks * 512) of single-link regular files across a tree
without reading file data, following symlinks, opening devices for I/O, or updating atime.
Limits: point-in-time sample with no consistency across concurrent edits and no claim of
reclaimable space; vanishing entries may be skipped. Any wrong mount (root or visited entry),
missing mount evidence, unreadable directory, failed operation, or cancellation yields None.
Memory and owned descriptors stay bounded by depth; a blocked syscall cannot be bounded. The
borrowed root descriptor stays open on every exit.
"""

import os
import stat

from . import retention


def _same_mount(fd, expected):
    actual = retention.mount_id(fd)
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
        if not stat.S_ISDIR(os.fstat(fd).st_mode) or not _same_mount(fd, mount):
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
                    if not _same_mount(entry_fd, mount):
                        return None
                    info = os.fstat(entry_fd)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        blocks = getattr(info, "st_blocks", None)
                        if blocks is None or blocks < 0:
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
                    if not _same_mount(child_fd, mount):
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
