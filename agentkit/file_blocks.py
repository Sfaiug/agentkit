"""Read-only estimate of file data in automatic removals.

Walk once from / through no-follow descriptors. Only directory listings read data,
with access times suppressed. Watch directories and directly named files until the
walk ends so a rename between trees cannot earn the same blocks twice, even within
one filesystem timestamp tick.
"""

from contextlib import contextmanager, suppress
import ctypes
import os
from pathlib import Path
import stat

from . import retention


def _mount(fd):
    # A bind mount can have the same device and inode as the original.
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        for line in info:
            if line.startswith(b"mnt_id:"):
                return int(line.partition(b":")[2])
    raise OSError("unknown mount")


def _verify(info, other):
    if not os.path.samestat(info, other) or info.st_mode != other.st_mode:
        raise OSError("entry moved")
    if stat.S_ISREG(info.st_mode):
        blocks = getattr(info, "st_blocks", None)
        if (info.st_nlink != 1 or other.st_nlink != 1 or info.st_ctime_ns != other.st_ctime_ns
                or blocks is None or blocks < 0 or blocks != getattr(other, "st_blocks", None)):
            raise OSError("shared or changing file")


@contextmanager
def _opened(parent, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        yield fd, info
        _verify(info, os.lstat(name, dir_fd=parent))
    finally:
        os.close(fd)


def estimate(plan):
    """Return allocated file bytes and whether any planned data was unverifiable."""
    roots = {}
    incomplete = False
    for item in plan:
        if item["action"] != "remove" or "id" in item or item.get("kind") in ("branch", "remote-branch"):
            continue
        path = Path(item["path"])
        if path.is_absolute():
            if ".." in path.parts or not path.name:
                incomplete = True
                continue
            node = roots
            for part in path.parts[1:]:
                node = node.setdefault(part, {})
            node["."] = True  # Remove this entry as well as any named descendants.
    if not roots:
        return 0, incomplete

    libc = ctypes.CDLL(None)
    if not hasattr(libc, "inotify_init1") or not hasattr(os, "O_PATH"):
        return 0, True
    queue = libc.inotify_init1(os.O_CLOEXEC)
    if queue < 0:
        return 0, True
    watched, file_parents, sizes = set(), {}, {}

    def entries(fd, info, planned, mount, watch):
        nonlocal incomplete
        if watch is not None:
            try:
                with _opened(fd, ".", retention.read_flags(directory=True)) as (read, opened):
                    _verify(info, opened)
                    if _mount(read) != mount:
                        raise OSError("directory mount changed")
                    with os.scandir(read) as listing:
                        for entry in listing:
                            # Defer only known directories. Verify unknown types as they arrive.
                            planned.setdefault(entry.name, {})["."] = True
                            with suppress(OSError):
                                if entry.is_dir(follow_symlinks=False):
                                    continue
                            yield entry.name, planned.pop(entry.name)
            except OSError:
                incomplete = True
        # A failed listing can still allow lookup of explicitly planned names.
        yield from planned.items()

    def visit(parent, name, planned, tree, mount=None, parent_watch=None):
        nonlocal incomplete
        take = planned.pop(".", False)
        children = {}
        watch = None
        try:
            before = os.lstat(name, dir_fd=parent)
            directory = stat.S_ISDIR(before.st_mode)
            if not directory:
                if planned:
                    incomplete = True
                if not take or not stat.S_ISREG(before.st_mode):
                    return
            with _opened(parent, name, os.O_PATH) as (fd, info):
                _verify(info, before)
                if take or mount is not None:
                    mount = mount or _mount(parent)
                    if mount is None or _mount(fd) != mount:
                        raise OSError("unknown or nested mount")
                if take and (directory or parent_watch is None):
                    key = info.st_dev, info.st_ino
                    if key in watched:
                        raise OSError("duplicate entry")
                    # IN_ONESHOT removes the watch on attribute, name or directory changes.
                    watch = libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(), 0x80000fc4)
                    if watch < 0:
                        incomplete = True
                        watch = None
                    else:
                        watched.add(key)
                        sizes[watch] = 0
                if directory:
                    for child, branch in entries(fd, info, planned, mount, watch):
                        yield visit(fd, child, branch, children, mount, watch)
                elif watch is not None:
                    # A bind alias can name a file under a directory we also list.
                    folder = os.fstat(parent)
                    file_parents[watch] = folder.st_dev, folder.st_ino
            if not directory and (watch or parent_watch):
                sizes[watch or parent_watch] += info.st_blocks * 512
            if watch is None:
                tree.update(children)
            else:
                tree[watch] = children
        except (OSError, ValueError):
            incomplete = True

    try:
        tree = {}
        stack = [visit(None, "/", roots, tree)]
        while stack:
            if child := next(stack[-1], None):
                stack.append(child)
            else:
                stack.pop()
        total = 0
        pending = [tree]
        while pending:
            for watch, children in pending.pop().items():
                # Test the watch itself so a full event queue cannot lose unrelated totals.
                if libc.inotify_rm_watch(queue, watch):
                    incomplete = True
                elif file_parents.get(watch) not in watched:
                    total += sizes[watch]
                    pending.append(children)
        return total, incomplete
    finally:
        os.close(queue)
