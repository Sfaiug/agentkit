"""Estimate, reserve and wait for room for a review's private copy or pinned checkouts.

Each copy under way holds a claim: an empty file in `config.STATE / "review-space"` named for its
device and bytes, locked until the copy is ready. The kernel drops that lock however that ended, so
an unlocked claim is over and the next decision deletes it."""

from collections import namedtuple
import fcntl
import os
import re
import stat
import tempfile
import time
from contextlib import ExitStack, contextmanager, nullcontext, suppress

from . import config, host, record


POLL = 10    # seconds between scans while the copy won't fit
MARK = 512   # bytes the next save can add to a run record: `turns.mark_wait`'s mark and new defaults
UNAVAILABLE = OSError, AttributeError, NotImplementedError, TypeError, OverflowError

# Small files and directories `git clone --mirror` and `_review_index` create on every review
# copy (HEAD, config, config.lock, description, template exclude, origin/HEAD, scratch owner,
# default sample hooks and the .git directory skeleton). Typical logical byte sizes keep
# unknown-unit fallbacks realistic while known units round each entry to the destination block.
_GIT_ADMIN_SIZES = (
    *(32,) * 13,
    *(256,) * 7,
    *(1536,) * 12,
    *(5120,) * 2,
)

GitInputs = namedtuple(
    "GitInputs",
    ("index", "index_listing", "refs_listing", "packed_refs", "oid_bytes", "exclude", "alternates",
     "dirty",     # byte paths that can become new objects; None, where unknown, means every path
     "staged"),   # Git's listing of the paths staged, None as above
    defaults=(None, b"", None, None, 20, None, None, None, None),
)


def _round(size, unit):
    return (size + unit - 1) // unit * unit


def _file_size(path):
    if path is None:
        return 0
    with suppress(OSError):
        info = os.stat(path)
        if stat.S_ISREG(info.st_mode):
            return info.st_size
    return 0


class _Snapshot:
    """Git data the copy's first `git add -A` and `write-tree` can create: a loose object for each
    changed file or link and for each directory above a changed path, deletions included."""

    def __init__(self, dirty, oid_bytes, unit):
        self.dirty, self.oid_bytes, self.unit = dirty, oid_bytes, unit
        self.objects = self.bytes = 0
        self.folders = {b""} if dirty else set()
        for path in dirty or ():
            # Git lists a nested repository whole as `<dir>/` and stores only a link to its commit.
            parent = path.rstrip(b"/").rpartition(b"/")[0]
            while parent not in self.folders:
                self.folders.add(parent)
                parent = parent.rpartition(b"/")[0]

    def _add(self, size):
        self.objects += 1
        # Random data grows when deflated: zlib adds under 1/1024, its own and Git's header.
        # The object's name also takes an entry in its fan-out directory.
        self.bytes += _round(size + (size >> 10) + 64, self.unit) + 2 * self.oid_bytes + 32

    def file(self, path, size):
        if self.dirty is None or path in self.dirty:
            self._add(size)
            # Its index entry, in the snapshot's index and the lock file that replaces it.
            self.bytes += 2 * (50 + self.oid_bytes + len(path))

    def folder(self, path, entries, names):
        if self.dirty is None or path in self.folders:
            self._add(entries * (8 + self.oid_bytes) + names)

    def index(self, listing):
        """The trees `write-tree` makes of an index that lists these paths."""
        folders = {}
        for path in listing.split(b"\0"):
            while path:
                parent, _, name = path.rpartition(b"/")
                names = folders.setdefault(parent, set())
                if name in names:
                    break
                names.add(name)
                path = parent
        for path, names in folders.items():
            self.folder(path, len(names), sum(map(len, names)))

    def total(self):
        # A loose object's directory is named for the first byte of its id.
        return _round(self.bytes, self.unit) + min(self.objects, 256) * self.unit


def _scan(source, inputs, unit, snapshot=None, prefix=b""):
    """(working_file_bytes, working_dir_bytes) for one tree walked through `inputs`, telling
    `snapshot` each file, link and directory."""
    # Keep the known subtotal when a live suite removes an entry or a directory can't be read.
    files = dirs = count = names = 0
    with suppress(OSError), inputs(source) as entries:
        for entry in entries:
            with suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                name = os.fsencode(entry.name)
                regular = stat.S_ISREG(info.st_mode)
                if stat.S_ISDIR(info.st_mode):
                    sub_files, sub_dirs = _scan(entry.path, inputs, unit, snapshot, prefix + name + b"/")
                    files += sub_files
                    dirs += sub_dirs
                elif regular or stat.S_ISLNK(info.st_mode):
                    if regular:
                        # copy2 can fill sparse holes and gives each hard link its own allocation.
                        files += _round(info.st_size, unit)
                    if snapshot:
                        snapshot.file(prefix + name, info.st_size)
                else:
                    continue
                count += 1
                names += len(name)
    if snapshot:
        snapshot.folder(prefix[:-1], count, names)
    return files, dirs + _round(32 * (count + 1) + names, unit)    # `.` and `..` take the extra 32


def _expanded_index_bytes(listing, oid_bytes):
    """Size of the full version-2 index `read-tree` writes, even from split, sparse or v4 sources."""
    paths = [path for path in listing.split(b"\0") if path]
    if not paths:
        return 0
    fixed = 42 + oid_bytes
    entries = sum(((fixed + len(path) + 8) & ~7) for path in paths)
    dirs = {b""}
    for path in paths:
        parent = path.rpartition(b"/")[0]
        while parent not in dirs:
            dirs.add(parent)
            parent = parent.rpartition(b"/")[0]
    # Include the TREE cache-tree extension `read-tree` writes for each directory.
    cache_tree = 8 + sum(len(folder.rpartition(b"/")[2]) + oid_bytes + 16 for folder in dirs)
    return 12 + oid_bytes + entries + cache_tree


def _refs_bytes(listing, packed_refs, oid_bytes):
    """Size of the plain-text `packed-refs` a mirror clone writes, whatever source ref backend."""
    if listing is None:
        return _file_size(packed_refs)
    # Annotated tags add a peeled `^<oid>\n` line; refnames cannot hold spaces.
    return len(listing) + listing.count(b" refs/tags/") * (oid_bytes * 2 + 2)


def _git_bytes(git, unit):
    oid_bytes = git.oid_bytes
    refs = _round(_refs_bytes(git.refs_listing, git.packed_refs, oid_bytes) + 64, unit)
    # Disposable write-tree index plus full private checkout/.git/index created by read-tree.
    index_size = max(_file_size(git.index), _expanded_index_bytes(git.index_listing, oid_bytes), 32)
    indexes = 2 * _round(index_size, unit)
    exclude = _round(_file_size(git.exclude), unit)
    alt_line = 4 * len(os.fsencode(git.alternates)) if git.alternates is not None else 256
    alternates = _round(_file_size(git.alternates) + max(alt_line, 256), unit)
    admin = sum(_round(size, unit) for size in _GIT_ADMIN_SIZES)
    return indexes + refs + exclude + alternates + admin


def _needed(source, inputs, unit, git=None):
    measured = git() if callable(git) else git
    if measured is None:
        return _scan(source, inputs, unit)[0]
    snapshot = _Snapshot(measured.dirty, measured.oid_bytes, unit)
    # What is staged can differ from the files, so its trees come on top of the snapshot's.
    paths = measured.staged
    staged = _Snapshot(None if paths is None else set(filter(None, paths.split(b"\0"))),
                       measured.oid_bytes, unit)
    staged.index(measured.index_listing)
    return (sum(_scan(source, inputs, unit, snapshot)) + _git_bytes(measured, unit)
            + snapshot.total() + staged.total())


def _record_bytes(run_dir, device, unit):
    """Room for the whole sibling `record._write_state` writes before it replaces run.json.

    Free room already reflects the old record. Only a regular one known to share the copy's device
    counts: it is measured by name, so a link is never followed and a pipe never opened."""
    with suppress(OSError):
        info = os.lstat(run_dir / "run.json")
        if stat.S_ISREG(info.st_mode) and info.st_dev == device:
            return _round(info.st_size + MARK, unit)
    return 0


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


def _shortfall(held, parent, price, run_dir):
    """Claim the copy's bytes until `held` ends, or return them and the room that is too small."""
    unit = 1
    with suppress(*UNAVAILABLE):
        fragment = os.statvfs(parent).f_frsize
        if isinstance(fragment, int) and fragment > 0:
            unit = fragment
    needed = price(unit)
    folder = config.STATE / "review-space"
    try:
        with config.seat_file_lock(folder.with_suffix(".lock")):
            folder.mkdir(mode=0o700, exist_ok=True)
            device = os.stat(parent).st_dev
            # Measured here: a save can grow the record during the scan or the wait for this lock.
            if run_dir:
                needed += _record_bytes(run_dir, device, unit)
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


def for_copy(source, parent, inputs, log, *, git=None):
    run_dir = parent.parent
    return _reserve(parent, lambda unit: _needed(source, inputs, unit, git), log,
                    lambda: record.stop_check(run_dir), run_dir)


def for_trees(sizes, log, check_stop):
    """Reserve all pinned trees together. Each path gets its own blocks even for identical blobs."""
    def price(unit):
        return sum(_round(size, unit) * count for size, count in sizes.items())

    return _reserve(config.WT, price, log, check_stop)


@contextmanager
def _reserve(parent, price, log, check_stop, run_dir=None):
    with ExitStack() as held:
        if short := _shortfall(held, parent, price, run_dir):
            from . import turns     # turns imports gitcall
            needed, free = short
            with suppress(OSError):
                log(f"waiting for disk space for the review copy: need {needed} bytes, "
                    f"{free} bytes free beside other copies")
            with turns.waiting(run_dir, "review space") if run_dir else nullcontext() as mark:
                while short:
                    check_stop()
                    if mark:
                        mark(POLL)
                    time.sleep(POLL)
                    short = _shortfall(held, parent, price, run_dir)
            check_stop()
        yield
