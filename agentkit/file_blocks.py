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
def _opened(parent, name, flags, verify=_verify):
    fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        yield fd, info
        verify(info, os.lstat(name, dir_fd=parent))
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
    watched, direct = set(), {}
    owners, shared, folders = {}, {}, {}

    def observe(info):
        key = info.st_dev, info.st_ino
        if key in owners:
            # A move can follow an unrelated event that consumed the first watch.
            owners[key] = None
            raise OSError("duplicate entry")
        if stat.S_ISREG(info.st_mode) and key not in shared:
            # A failed lookup can precede a move and a change in link count.
            owners[key] = None
        return key

    def verify_entry(expected, actual):
        try:
            _verify(expected, actual)
        except OSError:
            observe(actual)
            raise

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
                    if retention.mount_id(read) != mount:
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

    def visit(parent, name, planned, tree, links, files, mount=None, parent_watch=None):
        nonlocal incomplete
        take = planned.pop(".", False)
        children = {}
        descendants = leaves = None
        watch = None
        try:
            before = os.lstat(name, dir_fd=parent)
            key = observe(before)
            directory = stat.S_ISDIR(before.st_mode)
            if not directory:
                if planned:
                    incomplete = True
                if not take or not stat.S_ISREG(before.st_mode):
                    return
            with _opened(parent, name, os.O_PATH, verify_entry) as (fd, info):
                verify_entry(before, info)
                if take or mount is not None:
                    mount = mount or retention.mount_id(parent)
                    if mount is None or retention.mount_id(fd) != mount:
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
                    del owners[key]
                elif take and (directory or parent_watch is None):
                    if key in watched:
                        raise OSError("duplicate entry")
                    watch = add_watch(fd, _TREE_CHANGED if directory else _FILE_CHANGED)
                    if watch is not None:
                        watched.add(key)
                if directory:
                    descendants, leaves = {}, {}
                    for child, branch in entries(fd, info, planned, mount, watch):
                        yield visit(fd, child, branch, children, descendants, leaves, mount, watch)
                elif watch is not None:
                    # A bind alias can name a file under a directory we also list.
                    folder = os.fstat(parent)
            if multiple or descendants:
                links[name] = info, mount, descendants
            elif not directory and (watch or parent_watch):
                if watch is not None:
                    direct[key] = folder.st_dev, folder.st_ino
                if watch is not None or info.st_blocks:
                    owners[key] = watch or parent_watch
                    files[name] = info, mount, None
                else:
                    # This verified single link has no credit to retract if it moves.
                    del owners[key]
            if leaves:
                files[name] = info, mount, leaves
            if watch is None:
                tree.update(children)
            else:
                tree[watch] = children if directory else None
        except (OSError, ValueError):
            incomplete = True

    def confirm(parent, names, verified=None):
        nonlocal incomplete, total
        for name, (expected, mount, descendants) in names.items():
            subtotal = total
            mark = len(checked)
            try:
                with _opened(parent, name, os.O_PATH) as (fd, info):
                    _verify(expected, info)
                    if mount is not None and (retention.mount_id(parent) != mount
                                              or retention.mount_id(fd) != mount):
                        raise OSError("mount changed")
                    key = info.st_dev, info.st_ino
                    children = None
                    if descendants is not None:
                        if verified is not None:
                            # A parent can move after we check a shared name.
                            # Watch only moves/deletion so sibling changes stay local.
                            if key not in folders:
                                folders[key] = add_watch(fd, _MOVED)
                            children = {}
                        yield confirm(fd, descendants, children)
                if verified is not None:
                    verified[name] = key, children
                elif descendants is None and owners[key] in valid:
                    if key in direct:
                        checked.append((key, info.st_blocks * 512))
                    else:
                        total += info.st_blocks * 512
            except (OSError, ValueError):
                total = subtotal
                del checked[mark:]
                incomplete = True

    try:
        tree, links, files = {}, {}, {}
        _walk(visit(None, "/", roots, tree, links, files))
        valid = set()
        pending = [tree]
        while pending:
            for watch, children in pending.pop().items():
                if children is None:
                    # Keep direct file watches armed through the final name checks.
                    valid.add(watch)
                elif unchanged(watch):
                    valid.add(watch)
                    pending.append(children)

        total, checked, verified = 0, [], {}
        _walk(confirm(None, links, verified))
        # A link saved outside a listed directory can leave its watch intact,
        # even when the link is made during the shared-name checks.
        _walk(confirm(None, files))
        for key, size in checked:
            if direct[key] not in watched and unchanged(owners[key]):
                total += size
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
