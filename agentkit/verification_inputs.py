"""Whether a private verification checkout still holds its original entries as they were.

Git normalizes content and misses index changes, so this compares raw endpoints instead: the
types, permission bits and bytes or link targets of the root and every entry it held when frozen,
`.git` included.  Added entries are generated outputs.  Timestamps are not inputs; states between
the endpoints are not seen.  The caller owns the root and its parent and changes nothing during
either endpoint.
"""

from contextlib import contextmanager
import hashlib
import os
import stat

MAX_ENTRIES = 100_000  # entries frozen at most, root included; a larger checkout is refused
# held by path, where there is an O_PATH, which a Mac has not: only listing needs read access
_DIR = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
_FAILED = (OSError, ValueError, TypeError, MemoryError)  # anything else, such as a stop, propagates


@contextmanager
def _opened(name, flags, dir_fd):
    fd = os.open(name, flags | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def _record(dir_fd, name):
    """What must stay the same about entry `name`: its type, permission bits and bytes or target."""
    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    kind, mode = stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode)
    if kind == stat.S_IFDIR:
        return kind, mode
    if kind == stat.S_IFLNK:
        return kind, mode, os.readlink(name, dir_fd=dir_fd)
    if kind != stat.S_IFREG:
        raise OSError(f"unsupported file type: {name}")
    # Nothing changes during an endpoint, so this opens the regular file just seen, never a FIFO.
    digest = hashlib.sha256()
    with _opened(name, os.O_RDONLY, dir_fd) as fd:
        while chunk := os.read(fd, 1 << 18):
            digest.update(chunk)
    return kind, mode, digest.digest()


def _walk(root, tree, visit):
    """Call `visit(fd, node)`, which returns the `(name, subnode)` pairs to enter, on each directory
    depth first.  One directory is open at a time, moved from "/" by single no-follow steps, so
    no link is ever followed and no depth is too deep."""
    if not root.startswith("/"):
        raise OSError(f"relative root: {root}")
    fd = os.open("/", _DIR)

    def step(name):
        nonlocal fd
        old, fd = fd, os.open(name, _DIR, dir_fd=fd)
        os.close(old)

    try:
        for name in filter(None, root.split("/")):
            step(name)
        stack = [visit(fd, tree)]
        while stack:
            if stack[-1]:
                name, node = stack[-1].pop()
                step(name)
                stack.append(visit(fd, node))
            else:
                stack.pop()
                if stack:
                    step("..")
    finally:
        os.close(fd)


def freeze(root):
    """`guard() -> bool`, True while every original entry of `root` keeps its record, or None when
    the capture fails or `root/.git` lacks a regular HEAD and index."""
    tree, left = {}, MAX_ENTRIES - 1

    def capture(fd, node):
        # A directory's node maps "." to its own record, a subdirectory's name to its node and any
        # other entry's name to its record.
        nonlocal left
        node["."], subdirs = _record(fd, "."), []
        with (_opened(".", os.O_RDONLY | os.O_DIRECTORY, fd) as listing,
              os.scandir(listing) as entries):
            for entry in entries:
                if (left := left - 1) < 0:
                    raise OSError("more entries than MAX_ENTRIES")
                if entry.is_dir(follow_symlinks=False):
                    node[entry.name] = sub = {}
                    subdirs.append((entry.name, sub))
                else:
                    node[entry.name] = _record(fd, entry.name)
        return subdirs

    def match(fd, node):
        subdirs = []
        for name, want in node.items():
            if isinstance(want, dict):
                subdirs.append((name, want))
            elif _record(fd, name) != want:
                raise OSError(f"original entry changed: {name}")
        return subdirs

    try:
        _walk(path := os.fsdecode(root), tree, capture)
    except _FAILED:
        return None
    git = tree.get(".git")
    if not isinstance(git, dict) or any(
            not isinstance(git.get(name), tuple) or git[name][0] != stat.S_IFREG
            for name in ("HEAD", "index")):
        return None

    def guard():
        try:
            _walk(path, tree, match)
        except _FAILED:
            return False
        return True

    return guard
