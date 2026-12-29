"""Read-only estimate of file data in automatic removals.

List directories once through no-follow descriptors with access times suppressed.
Watch directories, directly named files and shared inodes through the final name
checks so a rename cannot earn extra blocks even within one timestamp tick.
"""

from collections import namedtuple
from contextlib import contextmanager, suppress
import ctypes
import os
from pathlib import Path
import stat

from . import retention


_Shared = namedtuple("_Shared", "info watch names")
_MOVED = 0xc00  # IN_MOVE_SELF | IN_DELETE_SELF
_FILE_CHANGED = _MOVED | 0x006  # IN_ATTRIB | IN_MODIFY
_TREE_CHANGED = _MOVED | 0x3c4  # IN_ATTRIB and child moves, creation or deletion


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
        if (info.st_nlink < 1 or info.st_nlink != other.st_nlink or info.st_ctime_ns != other.st_ctime_ns
                or info.st_size != other.st_size or info.st_mtime_ns != other.st_mtime_ns
                or blocks is None or blocks < 0 or blocks != getattr(other, "st_blocks", None)):
            raise OSError("changing file")


@contextmanager
def _opened(parent, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        yield fd, info
        _verify(info, os.lstat(name, dir_fd=parent))
    finally:
        os.close(fd)


def _walk(root):
    stack = [root]
    while stack:
        if child := next(stack[-1], None):
            stack.append(child)
        else:
            stack.pop()


def estimate(plan):
    """Return allocated file bytes and whether any planned data was unverifiable."""
    roots = {}
    incomplete = False
    for item in plan:
        if (item["action"] != "remove" or "id" in item
                or item.get("kind") in ("branch", "remote-branch")
                or item.get("empty")):
            continue
        if not os.path.isabs(item["path"]):
            continue
        try:
            # Match scandir's spelling even when the plan escaped valid filename bytes.
            path = Path(os.fsdecode(os.fsencode(item["path"])))
        except UnicodeError:
            incomplete = True
            continue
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
    singles, shared, folders = {}, {}, {}

    def drop_single(key):
        # A hard link added elsewhere leaves the first directory watch intact,
        # so retract its single-link subtotal if the inode reappears.
        if key not in singles:
            return False
        if entry := singles[key]:
            owner, blocks = entry
            sizes[owner] -= blocks
            singles[key] = None
        return True

    def add_watch(fd, events):
        nonlocal incomplete
        # IN_ONESHOT removes the watch at the first matching change.
        watch = libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(), 0x80000000 | events)
        if watch < 0:
            incomplete = True
            return None
        return watch

    def unchanged(watch):
        nonlocal incomplete
        # Test the watch itself so a full event queue cannot lose unrelated totals.
        if watch is None or libc.inotify_rm_watch(queue, watch):
            incomplete = True
            return False
        return True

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

    def visit(parent, name, planned, tree, links, mount=None, parent_watch=None):
        nonlocal incomplete
        take = planned.pop(".", False)
        children = {}
        descendants = None
        watch = None
        try:
            before = os.lstat(name, dir_fd=parent)
            directory = stat.S_ISDIR(before.st_mode)
            if not directory:
                if (stat.S_ISREG(before.st_mode) and before.st_nlink > 1
                        and drop_single((before.st_dev, before.st_ino))):
                    raise OSError("link count changed")
                if planned:
                    incomplete = True
                if not take or not stat.S_ISREG(before.st_mode):
                    return
            with _opened(parent, name, os.O_PATH) as (fd, info):
                key = info.st_dev, info.st_ino
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and drop_single(key):
                    raise OSError("link count changed")
                _verify(info, before)
                if take or mount is not None:
                    mount = mount or _mount(parent)
                    if mount is None or _mount(fd) != mount:
                        raise OSError("unknown or nested mount")
                multiple = not directory and info.st_nlink > 1
                if key in shared:
                    # Re-adding the inode watch after a move could hide the
                    # invalidation of the first name.
                    _verify(shared[key].info, info)
                elif multiple:
                    if key in watched:
                        raise OSError("link count changed")
                    shared[key] = _Shared(info, add_watch(fd, _FILE_CHANGED), set())
                elif take and (directory or parent_watch is None):
                    if key in watched or (not directory and key in singles and singles[key] is None):
                        raise OSError("duplicate entry")
                    watch = add_watch(fd, _TREE_CHANGED)
                    if watch is not None:
                        watched.add(key)
                        sizes[watch] = 0
                elif not directory and drop_single(key):
                    raise OSError("duplicate entry")
                if directory:
                    descendants = {}
                    for child, branch in entries(fd, info, planned, mount, watch):
                        yield visit(fd, child, branch, children, descendants, mount, watch)
                elif watch is not None:
                    # A bind alias can name a file under a directory we also list.
                    folder = os.fstat(parent)
                    file_parents[watch] = folder.st_dev, folder.st_ino
            if multiple or descendants:
                links[name] = info, mount, descendants
            elif not directory and (watch or parent_watch):
                size = info.st_blocks * 512
                sizes[watch or parent_watch] += size
                if watch is None:
                    singles[key] = parent_watch, size
            if watch is None:
                tree.update(children)
            else:
                tree[watch] = children
        except (OSError, ValueError):
            incomplete = True

    def confirm(parent, links, verified):
        nonlocal incomplete
        for name, (expected, mount, descendants) in links.items():
            try:
                with _opened(parent, name, os.O_PATH) as (fd, info):
                    _verify(expected, info)
                    if mount is not None and (_mount(parent) != mount or _mount(fd) != mount):
                        raise OSError("mount changed")
                    key = info.st_dev, info.st_ino
                    children = None
                    if descendants is not None:
                        # A parent can move after we check its leaf. Watch only
                        # moves/deletion here so sibling changes stay local.
                        if key not in folders:
                            folders[key] = add_watch(fd, _MOVED)
                        children = {}
                        yield confirm(fd, descendants, children)
                verified[name] = key, children
            except (OSError, ValueError):
                incomplete = True

    try:
        tree, links = {}, {}
        _walk(visit(None, "/", roots, tree, links))
        total = 0
        pending = [tree]
        while pending:
            for watch, children in pending.pop().items():
                if unchanged(watch) and file_parents.get(watch) not in watched:
                    total += sizes[watch]
                    pending.append(children)

        verified = {}
        _walk(confirm(None, links, verified))
        stable = {key for key, watch in folders.items() if unchanged(watch)}
        pending = [(None, verified)]
        while pending:
            folder, branch = pending.pop()
            for name, (key, children) in branch.items():
                if children is None:
                    shared[key].names.add((folder, name))
                elif key in stable:
                    pending.append((key, children))
        for info, watch, names in shared.values():
            if len(names) != info.st_nlink or not unchanged(watch):
                incomplete = True
            else:
                total += info.st_blocks * 512
        return total, incomplete
    finally:
        os.close(queue)
