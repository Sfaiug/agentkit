"""Read-only estimate of file data in automatic removals.

Walk once from / through no-follow descriptors. Only directory listings read data,
with access times suppressed. Watch directories and directly named files until the
walk ends so a rename between trees cannot earn the same blocks twice, even within
one filesystem timestamp tick.
"""

from contextlib import contextmanager, ExitStack
import ctypes
import os
from pathlib import Path
import stat
import struct
from typing import NamedTuple

from . import retention


class Estimate(NamedTuple):
    bytes: int
    incomplete: bool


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


def _changes(queue):
    changed = set()
    header = struct.Struct("iIII")  # inotify_event, followed by its padded name
    while True:
        try:
            events = os.read(queue, 65536)
        except BlockingIOError:
            return changed
        offset = 0
        while offset < len(events):
            watch, _, _, length = header.unpack_from(events, offset)
            if watch < 0:
                raise OSError("lost directory changes")
            changed.add(watch)
            offset += header.size + length


def estimate(plan):
    roots = set()
    incomplete = False
    for item in plan:
        if item["action"] != "remove" or "id" in item or item.get("kind") in ("branch", "remote-branch"):
            continue
        path = Path(item["path"])
        if path.is_absolute():
            if ".." in path.parts or not path.name:
                incomplete = True
            else:
                roots.add(Path("/", *path.parts[1:]))
    if not roots:
        return Estimate(0, incomplete)

    libc = ctypes.CDLL(None)
    if not hasattr(libc, "inotify_init1") or not hasattr(os, "O_PATH"):
        return Estimate(0, True)
    queue = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if queue < 0:
        return Estimate(0, True)
    watched, file_parents = set(), {}

    def visit(parent, name, mount, tree, root=False):
        nonlocal incomplete
        try:
            before = os.lstat(name, dir_fd=parent)
            directory = stat.S_ISDIR(before.st_mode)
            if not directory and not stat.S_ISREG(before.st_mode):
                return 0
            flags = retention.read_flags(directory=True) if directory else os.O_PATH
            with _opened(parent, name, flags) as (fd, info):
                _verify(info, before)
                if mount is None or _mount(fd) != mount:
                    raise OSError("unknown or nested mount")
                size = 0 if directory else info.st_blocks * 512
                if not directory and not root:
                    return size
                # IN_ATTRIB, IN_MOVE, IN_CREATE, IN_DELETE, IN_DELETE_SELF, IN_MOVE_SELF.
                watch = libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(), 0xfc4)
                key = info.st_dev, info.st_ino
                if watch < 0 or key in watched:
                    raise OSError("cannot verify a distinct entry")
                watched.add(key)
                children = {}
                if directory:
                    try:
                        with os.scandir(fd) as entries:
                            for entry in entries:
                                size += visit(fd, entry.name, mount, children)
                    except OSError:
                        incomplete = True
                else:
                    # A bind alias can name a file directly under a directory we also list.
                    folder = os.fstat(parent)
                    file_parents[watch] = folder.st_dev, folder.st_ino
            tree[watch] = size, children
        except (OSError, ValueError, RecursionError):
            incomplete = True
        return 0

    try:
        pending = []
        for path in sorted(roots):
            if any(parent in roots for parent in path.parents):
                continue
            tree = {}
            try:
                with ExitStack() as stack:
                    parent = None
                    for part in path.parts[:-1]:
                        parent, _ = stack.enter_context(_opened(parent, part, os.O_PATH | os.O_DIRECTORY))
                    visit(parent, path.name, _mount(parent), tree, root=True)
                pending.append(tree)
            except (OSError, ValueError):
                incomplete = True
        changed = _changes(queue)
    except OSError:
        return Estimate(0, True)
    finally:
        os.close(queue)

    total = 0
    while pending:
        for watch, (size, children) in pending.pop().items():
            if watch not in changed and file_parents.get(watch) not in watched:
                total += size
                pending.append(children)
    return Estimate(total, incomplete or bool(changed))
