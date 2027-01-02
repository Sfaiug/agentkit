"""Read-only estimate of file data in automatic removals.

List directories once through no-follow descriptors with access times suppressed.
Watch allocated inodes and their parent chains through the final name checks so
a rename cannot earn extra blocks even within one timestamp tick.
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
    # The kernel limit is shared by all applications running as this user.
    try:
        remaining = int(Path("/proc/sys/fs/inotify/max_user_watches").read_text()) // 4
    except (OSError, ValueError):
        return 0, True
    queue = libc.inotify_init1(os.O_CLOEXEC)
    if queue < 0:
        return 0, True
    owners, shared, folders = {}, {}, {}

    def observe(info):
        key = info.st_dev, info.st_ino
        if key in owners:
            owners[key] = None
            raise OSError("duplicate entry")
        if remaining > 0 and stat.S_ISREG(info.st_mode) and key not in shared:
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
        nonlocal remaining
        if remaining <= 0:
            raise OSError("watch budget exhausted")
        # IN_ONESHOT removes the watch at the first matching change.
        watch = libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(), 0x80000000 | events)
        if watch < 0:
            raise OSError("cannot watch entry")
        remaining -= 1
        return watch

    def unchanged(watch):
        nonlocal incomplete
        # Test the watch itself so a full event queue cannot lose unrelated totals.
        if watch is None or libc.inotify_rm_watch(queue, watch):
            incomplete = True
            return False
        return True

    def entries(fd, info, planned, mount, take):
        nonlocal incomplete
        if take:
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

    def visit(parent, name, planned, names, mount=None, parent_writable=True):
        nonlocal incomplete
        take = planned.pop(".", False)
        children = None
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
                # Direct inputs and shared names need final checks even when empty.
                multiple = info.st_nlink > 1
                keep_file = not directory and (mount is None or multiple or info.st_blocks > 0)
                if take or mount is not None:
                    mount = mount or retention.mount_id(parent)
                    if mount is None or retention.mount_id(fd) != mount:
                        raise OSError("unknown or nested mount")
                if directory:
                    # Arm parents before their children. A sibling rename must
                    # leave the evidence for other names intact.
                    if key not in folders:
                        folders[key] = add_watch(fd, _MOVED)
                    children = {}
                    # Unlink needs write and search access only in the immediate parent.
                    writable = os.access(".", os.W_OK | os.X_OK, dir_fd=fd, effective_ids=True)
                    for child, branch in entries(fd, info, planned, mount, take):
                        yield visit(fd, child, branch, children, mount, writable)
                elif not parent_writable:
                    incomplete = True
                    # Remember the inode but withhold this name from confirmation.
                    if keep_file:
                        return
                elif key in shared:
                    # Never re-arm a watch consumed by a change to an earlier name.
                    _verify(shared[key].info, info)
                elif keep_file:
                    watch = add_watch(fd, _FILE_CHANGED)
                    if multiple:
                        shared[key] = _Shared(info, watch, set())
                        del owners[key]
                    else:
                        owners[key] = watch
            if children or keep_file:
                names[name] = info, mount, children
            elif not directory:
                # A verified zero-block single link has no credit to retract if it moves.
                owners.pop(key, None)
        except (OSError, ValueError):
            incomplete = True

    def confirm(parent, names, verified):
        nonlocal incomplete
        for name, (expected, mount, descendants) in names.items():
            try:
                with _opened(parent, name, os.O_PATH) as (fd, info):
                    _verify(expected, info)
                    if mount is not None and (retention.mount_id(parent) != mount
                                              or retention.mount_id(fd) != mount):
                        raise OSError("mount changed")
                    key = info.st_dev, info.st_ino
                    if descendants is None:
                        value = info.st_blocks * 512
                    else:
                        value = {}
                        yield confirm(fd, descendants, value)
                verified[name] = key, value
            except (OSError, ValueError):
                incomplete = True

    def confirmed(root, stable):
        pending = [(None, root)]
        while pending:
            folder, branch = pending.pop()
            for name, (key, value) in branch.items():
                if isinstance(value, dict):
                    if key in stable:
                        pending.append((key, value))
                else:
                    yield folder, name, key, value

    try:
        names, verified = {}, {}
        _walk(visit(None, "/", roots, names))
        _walk(confirm(None, names, verified))
        stable = {key for key, watch in folders.items() if unchanged(watch)}
        total = 0
        for folder, name, key, size in confirmed(verified, stable):
            if key in shared:
                shared[key].names.add((folder, name))
            elif unchanged(owners[key]):
                total += size
        for info, watch, links in shared.values():
            if len(links) != info.st_nlink or not unchanged(watch):
                incomplete = True
            else:
                total += info.st_blocks * 512
        return total, incomplete
    finally:
        os.close(queue)
