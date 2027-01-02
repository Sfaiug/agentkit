"""Conservative retention primitives. A name alone never proves temporary ownership."""

from contextlib import ExitStack, contextmanager, suppress
import ctypes
import errno
import fcntl
import fnmatch
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import time
import tomllib
import zlib

from . import closed_stream, config, harness, record as run_record

EPHEMERAL_AGE = 86400            # ~/.agentkit/tmp older than a day goes
INTERRUPTED_AGE = 86400          # a dead writer is not a reason to keep yesterday's tmp
PRESSURE_AGE = 86400             # even a full disk keeps yesterday's diagnostics
MARKER = ".agentkit-ephemeral.json"
KINDS = {"smoke", "viewer", "update"}


def present(path):
    """Existence without dereferencing a symlink (even stat-through-link updates its atime)."""
    return os.path.lexists(path)


def safe(path, names=1):
    """No symlink ancestors, foreign owners, special files or regular files with more than
    `names` names (hard links)."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        return False
    try:
        for parent in (*reversed(path.parents), path):
            info = parent.lstat()
            if stat.S_ISLNK(info.st_mode):
                return False
        info = path.lstat()
        return (info.st_uid == os.getuid() and
                (stat.S_ISDIR(info.st_mode) or
                 (stat.S_ISREG(info.st_mode) and info.st_nlink <= names)))
    except OSError:
        return False


def mount_id(fd):
    # A bind mount can have the same device and inode as the original.
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        for line in info:
            if line.startswith(b"mnt_id:"):
                return int(line.partition(b":")[2])
    raise OSError("unknown mount")


def read_flags(directory=False):
    # O_NOATIME makes planning read-only even when callers compare access timestamps.
    # If unavailable/denied we decline collection rather than restore timestamps afterwards.
    if not hasattr(os, "O_NOATIME"):
        raise OSError("cannot read without changing metadata")
    return os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | (os.O_DIRECTORY if directory else 0)


@contextmanager
def _closing(close):
    # Secondary close errors (e.g. EIO on a descriptor or retried flushes) must not mask a primary failure.
    try:
        yield
    except BaseException:
        with suppress(OSError, MemoryError):
            close()
        raise
    else:
        close()


@contextmanager
def reading(path, directory=False):
    flags = read_flags(directory)
    if not safe(path):
        raise OSError(f"cannot read without changing metadata: {path}")
    # A FIFO can replace a regular file after safe() returns.
    fd = os.open(path, flags | os.O_NONBLOCK)
    with _closing(lambda: os.close(fd)):
        yield fd


def _maybe_dir(entry):
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        # Uncertain type: keep the entry so one failure never suppresses sibling folders.
        return True


def children(path, *, directories=False):
    try:
        with reading(path, directory=True) as fd:
            if directories:
                try:
                    with os.scandir(fd) as entries:
                        names = [entry.name for entry in entries if _maybe_dir(entry)]
                except (OSError, NotImplementedError, TypeError):
                    names = os.listdir(fd)
            else:
                names = os.listdir(fd)
            return sorted(Path(path) / name for name in names)
    except OSError:
        return []


def read_bytes(path):
    with reading(path) as fd, os.fdopen(fd, "rb", closefd=False) as fh:
        return fh.read()


def read_json(path):
    try:
        value = json.loads(read_bytes(path))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, RecursionError):
        return None


def _stat_fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def fingerprint(path):
    return _stat_fingerprint(path.lstat())


def tree(path, sockets=None, permitted=None):
    """Snapshot a tree without following links. None means ownership is not established."""
    if permitted is not None and not permitted(path):
        return None
    if not safe(path):
        return None
    found = {str(path): fingerprint(path)}
    if path.is_dir():
        try:
            with reading(path, directory=True) as fd:
                entries = os.listdir(fd)
            for name in sorted(entries):
                child = path / name
                if permitted is not None and not permitted(child):
                    return None
                # Links inside a disposable tree are unlinked, never traversed. Their targets
                # may be foreign; only the link itself belongs to this directory.
                if child.is_symlink():
                    if child.lstat().st_uid != os.getuid():
                        return None
                    found[str(child)] = fingerprint(child)
                elif stat.S_ISSOCK(child.lstat().st_mode):
                    # Only a registered smoke tree opts into stale socket removal. Inspect
                    # kernel state without connecting, sending requests or waking a server.
                    if (sockets is None or child.lstat().st_uid != os.getuid()
                            or socket_active(child, sockets)):
                        return None
                    found[str(child)] = fingerprint(child)
                else:
                    sub = tree(child, sockets, permitted)
                    if sub is None:
                        return None
                    found.update(sub)
        except OSError:
            return None
    return found


def unix_sockets():
    """Filesystem sockets still held by the kernel; None means they cannot be proven dead."""
    try:
        lines = Path("/proc/net/unix").read_text().splitlines()
        if not lines or not lines[0].startswith("Num"):
            return None
        return {parts[7] for line in lines[1:] if len(parts := line.split(maxsplit=7)) == 8
                and not parts[7].startswith("@")}
    except OSError:
        return None


def socket_active(path, sockets):
    # Relative bind names have no recorded cwd. Conservatively protect any matching basename.
    return str(path) in sockets or any(not name.startswith("/") and Path(name).name == path.name
                                       for name in sockets)


def resolved_directory(path):
    # Check traversal before resolving links. Even strict realpath on Python 3.11
    # can collapse file/.. where the filesystem would reject the path.
    if not path or not os.path.isdir(path):
        raise ValueError("invalid directory")
    return Path(os.path.realpath(path, strict=True))


def git_pointer(base, data, prefix=b"gitdir: "):
    # Git writes a line ending after the path. Other whitespace belongs to the name.
    value = data.rstrip(b"\r\n")
    if not value.startswith(prefix) or len(value) == len(prefix):
        raise ValueError("invalid git pointer")
    return base / os.fsdecode(value[len(prefix):])


def git_directory(repo, *, follow_links=False, resolve=resolved_directory):
    path = repo / ".git"
    if follow_links and path.is_symlink():
        path.stat()  # Check traversal before realpath, as in resolved_directory.
        path = Path(os.path.realpath(path, strict=True))
    if not safe(path):
        raise ValueError("unsafe git directory")
    if path.is_file():
        # A linked gitfile still names its directory relative to the checkout.
        path = resolve(git_pointer(repo, read_bytes(path)))
    if not safe(path):
        raise ValueError("unsafe git directory")
    return path


def common_directory(repo):
    """The repository a checkout is of: its own git directory, or the one a worktree's names
    (ak's own, at ~/agentkit: `versions`)."""
    return shared_directory(git_directory(repo))


def shared_directory(path, *, resolve=resolved_directory):
    """Follow a worktree's commondir from its own Git directory."""
    if not os.path.lexists(path / "commondir"):
        return path
    path = resolve(git_pointer(path, read_bytes(path / "commondir"), b""))
    if not safe(path):
        raise ValueError("unsafe git directory")
    return path


def git_ref(common, ref):
    if not ref.startswith("refs/heads/") or ".." in Path(ref).parts:
        return None
    path = common / ref
    if present(path):
        return read_bytes(path).decode().strip()
    packed = common / "packed-refs"
    if safe(packed):
        for line in read_bytes(packed).decode().splitlines():
            sha, _, name = line.partition(" ")
            if name == ref:
                return sha
    return None


def index_entries(path):
    """Read ordinary SHA-1 Git indexes without Git refreshing indexes or access timestamps.

    Split/sparse indexes, submodules, symlinks and unfamiliar index versions are deliberately
    ineligible. Retention must understand every tracked file before removing a checkout.
    """
    import struct
    data = read_bytes(path)
    magic, version, count = struct.unpack_from("!4sII", data)
    if magic != b"DIRC" or version not in (2, 3) or hashlib.sha1(data[:-20]).digest() != data[-20:]:
        raise ValueError("unsupported index")
    entries, offset = {}, 12
    for _ in range(count):
        start = offset
        mode = struct.unpack_from("!I", data, offset + 24)[0]
        oid = data[offset + 40:offset + 60]
        flags = struct.unpack_from("!H", data, offset + 60)[0]
        offset += 62
        if flags & 0x4000:
            offset += 2
        end = data.index(b"\0", offset)
        name = data[offset:end]
        offset = start + ((end - start + 8) // 8) * 8
        if (flags & 0x3000 or mode not in (0o100644, 0o100755) or not name
                or name.startswith(b"/") or b".." in name.split(b"/") or name in entries):
            raise ValueError("unsupported index entry")
        entries[name] = (mode, oid)
    # Lowercase index extensions are required; in particular `link` is a split index.
    while offset < len(data) - 20:
        signature, size = struct.unpack_from("!4sI", data, offset)
        if not signature[:1].isupper():
            raise ValueError("unsupported index extension")
        offset += 8 + size
    if offset != len(data) - 20:
        raise ValueError("invalid index extent")
    return entries


def git_hash(kind, data):
    return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()


def index_tree(entries):
    root = {}
    for name, entry in entries.items():
        parts, node = name.split(b"/"), root
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = entry
    def digest(node):
        data = b""
        for name, entry in sorted(node.items(), key=lambda pair: pair[0] +
                                  (b"/" if isinstance(pair[1], dict) else b"")):
            mode, oid = (0o40000, digest(entry)) if isinstance(entry, dict) else entry
            data += f"{mode:o} ".encode() + name + b"\0" + oid
        return git_hash(b"tree", data)
    return digest(root).hex()


def delivered_commit(state):
    review = state.get("review")
    return state.get("delivery_sha") or (review.get("head_sha") if isinstance(review, dict) else None)


def matches_blob(path, info, mode, oid):
    """Check the observed regular file against Git, reading at most its observed size."""
    if (mode not in (0o100644, 0o100755) or not stat.S_ISREG(info.st_mode)
            or bool(info.st_mode & 0o111) != (mode == 0o100755)):
        return False
    remaining = info.st_size
    digest = hashlib.new("sha1" if len(oid) == 20 else "sha256", f"blob {remaining}\0".encode())
    with reading(path) as fd:
        if _stat_fingerprint(os.fstat(fd)) != _stat_fingerprint(info):
            return False
        while remaining:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                return False
            digest.update(chunk)
            remaining -= len(chunk)
    return digest.digest() == oid


def _protected_patterns(junk, excluded=None):
    """Exclude-only patterns (`EXCLUDED` minus `JUNK`) that stay kept even inside cache dirs."""
    if excluded is None:
        from . import gitcall
        excluded = tuple(pat for pat in gitcall.EXCLUDED if pat not in gitcall.JUNK)
    junk_set = set(junk)
    return tuple(pat for pat in excluded if pat not in junk_set)


def disposable_path(path, *, mode=stat.S_IFREG, junk=None, protected=None):
    """Whether a relative checkout path with real-directory ancestors is disposable junk.

    Exclude-only patterns (such as editor recovery files) and nested `.git` entries stay
    kept at any depth, including under a disposable directory. Directory rules match real
    directories and their descendants; file rules match regular files only.
    """
    if junk is None or protected is None:
        from . import gitcall
        if junk is None:
            junk = gitcall.JUNK
        if protected is None:
            protected = _protected_patterns(junk)
    if isinstance(path, (str, os.PathLike)):
        text = os.fspath(path)
        parts = () if not text or text.endswith("/") else tuple(text.split("/"))
    else:
        parts = tuple(path)
    if not parts or any(part in ("", ".", "..", ".git") for part in parts):
        return False
    is_dir, is_reg = stat.S_ISDIR(mode), stat.S_ISREG(mode)
    for pat in protected:
        if pat.endswith("/"):
            if (any(fnmatch.fnmatch(part + "/", pat) for part in parts[:-1])
                    or (is_dir and fnmatch.fnmatch(parts[-1] + "/", pat))):
                return False
        elif any(fnmatch.fnmatch(part, pat) for part in parts):
            return False
    if any(fnmatch.fnmatch(part + "/", pat)
           for part in parts[:-1] for pat in junk if pat.endswith("/")):
        return is_dir or is_reg or stat.S_ISLNK(mode)
    if is_dir:
        return any(fnmatch.fnmatch(parts[-1] + "/", pat) for pat in junk if pat.endswith("/"))
    if is_reg:
        return any(fnmatch.fnmatch(parts[-1], pat) for pat in junk if not pat.endswith("/"))
    return False


def clean_worktree(repo, wt, state, junk):
    """Return the proven checkout commit or False, using no-atime reads without running Git."""
    import re
    import struct
    import zlib
    try:
        common, private = common_directory(repo), git_directory(wt)
        if (not safe(wt) or private.parent != common / "worktrees"
                or read_bytes(private / "gitdir").decode().strip() != str(wt / ".git")):
            return False
        raw = read_bytes(private / "HEAD").decode().strip()
        if not raw.startswith("ref: "):
            return False
        head = git_ref(common, raw[5:])
        if not head or not re.fullmatch("[0-9a-f]{40}", head):
            return False
        review = state.get("review") or {}
        delivered = delivered_commit(state)
        if delivered:
            if head != delivered:
                return False
        elif head != git_ref(common, "refs/heads/" + (state.get("target") or state.get("base") or "main")):
            return False               # legacy record with no delivery identity needs local proof
        expected_tree = review.get("tree_sha") if review.get("head_sha") == head else None
        if not expected_tree:
            # Legacy records may predate saved review identities. Loose commit objects provide
            # local evidence; packed-only legacy commits remain until evidence is available.
            data = zlib.decompress(read_bytes(common / "objects" / head[:2] / head[2:]))
            if git_hash(b"commit", data.split(b"\0", 1)[1]).hex() != head:
                return False
            expected_tree = data.split(b"\0", 1)[1].splitlines()[0].removeprefix(b"tree ").decode()
        entries = index_entries(private / "index")
        if index_tree(entries) != expected_tree:
            return False
        tracked = {str(wt / os.fsdecode(name)) for name in entries}
        parents = {parent for name in tracked for parent in Path(name).parents if wt in parent.parents}
        protected = _protected_patterns(junk)

        def permitted(path):
            if path == wt or path == wt / ".git" or str(path) in tracked or path in parents:
                return True
            # Verify real-directory ancestors via lstat so symlinks never satisfy directory rules.
            try:
                parts = path.relative_to(wt).parts
                current = wt
                for part in parts[:-1]:
                    current = current / part
                    if not stat.S_ISDIR(current.lstat().st_mode):
                        return False
                mode = path.lstat().st_mode
            except (OSError, ValueError):
                return False
            return disposable_path(parts, mode=mode, junk=junk, protected=protected)
        # Inspect tracked directories before scanning disposable dependencies or hashing
        # blobs. Unknown output makes the checkout ineligible regardless of traversal order.
        for directory in (wt, *sorted(parents)):
            if not safe(directory):
                return False
            with reading(directory, directory=True) as fd:
                if any(not permitted(directory / name) for name in os.listdir(fd)):
                    return False
        snapshot = tree(wt, permitted=permitted)
        if snapshot is None:
            return False
        for name, (mode, oid) in entries.items():
            path = wt / os.fsdecode(name)
            if not matches_blob(path, path.lstat(), mode, oid):
                return False
        return tree(wt, permitted=permitted) == snapshot and head
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, struct.error, zlib.error):
        return False


def process_dirs():
    return Path("/proc").iterdir()


def process_paths(*, own_locks=(), held=None):
    """Additional protection for orphaned writers holding a path after their owner exits.

    Login daemons may hide descriptors even from their own uid. They are not the recorded
    artifact writers: each candidate separately requires a dead process identity and a free
    writer lease. An unreadable *owner* is always treated as live by process_active. A missing
    process inventory, unlike individual disappearing/privileged descriptors, fails closed.
    If supplied, `held` gets just working directories and open files, excluding arguments.
    """
    paths = set()
    own_locks = {str(path) for path in own_locks}
    try:
        processes = list(process_dirs())
    except OSError:
        return None
    for proc in processes:
        try:
            if not proc.name.isdigit() or proc.stat().st_uid != os.getuid():
                continue
        except OSError:
            continue
        try:
            handles = list((proc / "fd").iterdir())
        except OSError:
            handles = []
        for link in [proc / "cwd", *handles]:
            try:
                target = os.readlink(link).removesuffix(" (deleted)")
                # Discount one descriptor per lock. Another waiter still pins the run.
                if target in own_locks and proc.name == str(os.getpid()):
                    own_locks.remove(target)
                    continue
                if target.startswith("/"):
                    paths.add(target)
                    if held is not None:
                        held.add(target)
            except OSError:
                pass
        try:
            for arg in (proc / "cmdline").read_bytes().split(b"\0"):
                if arg.startswith(b"/"):
                    paths.add(os.fsdecode(arg))
        except OSError:
            pass
    return paths


def busy(path, paths):
    prefix = str(path) + "/"
    return paths is None or any(p == str(path) or p.startswith(prefix) for p in paths)


def marker(path):
    return path / MARKER if path.is_dir() else path.with_name(path.name + MARKER)


def begin(path, kind, pid=None):
    """Best-effort ownership registration. Unregistrable artifacts stay outside collection."""
    path = Path(path)
    if kind not in KINDS or path.parent != config.TMP or not safe(path):
        return False
    record = {"version": 1, "kind": kind, "path": str(path), "created_at": time.time(),
              **run_record.process_owner(pid)}
    try:
        with marker(path).open("x") as fh:
            json.dump(record, fh)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError:
        return False
    return True


def finish(path):
    path = Path(path)
    if not safe(path):
        return False
    record = read_json(marker(path))
    if not record:
        return False
    record["finished_at"] = time.time()
    part = marker(path).with_name(marker(path).name + ".part")
    try:
        with part.open("x") as fh:
            json.dump(record, fh)
        part.replace(marker(path))
    except OSError:
        return False
    return True


@contextmanager
def artifact(path, kind):
    registered, lease = begin(path, kind), None
    if registered:
        try:
            lease = marker(path).open("r")
            fcntl.flock(lease, fcntl.LOCK_EX)
        except OSError:
            if lease:
                lease.close()
            lease = None
    try:
        yield path                     # retention must never prevent the actual operation
    finally:
        if registered:
            finish(path)
        if lease:
            lease.close()


def expired(value, now, age):
    import math
    return (type(value) in (int, float) and math.isfinite(value) and 0 < value <= now - age)


def throwaway(repo):
    """Is a run's repo one of the smoke suite's throwaway checkouts under ~/.agentkit/tmp.

    Those repos are made for one suite and deleted with it; the run records they
    leave behind name a checkout that no longer exists and belong to nobody, so
    gc collects them whole once they are old enough.  A run under ~/code keeps
    today's retention.
    """
    if not isinstance(repo, str) or not repo:
        return False
    try:
        path = Path(repo)
    except (OSError, ValueError):
        return False
    return path == config.TMP or config.TMP in path.parents


def writer_active(record):
    """Malformed or unreadable writer identity is uncertainty, never evidence of an exit."""
    pid, identity = record.get("pid"), record.get("process_identity")
    if pid is not None and (type(pid) is not int or pid <= 0):
        return True
    if identity is not None and (not isinstance(identity, dict) or not identity.get("boot")
                                 or type(identity.get("ticks")) is not int):
        return True
    try:
        return run_record.process_active(record)
    except (TypeError, ValueError, AttributeError):
        return True


def ephemeral_plan(now, pressure, paths):
    candidates = []
    sockets = unix_sockets()
    for path in children(config.TMP):
        if not safe(path) or path.name.endswith((MARKER, ".part")):
            continue
        receipt = marker(path)
        record = read_json(receipt)
        if (not record or record.get("version") != 1 or not isinstance(record.get("kind"), str) or record.get("kind") not in KINDS
                or record.get("path") != str(path) or "pid" not in record or writer_active(record)):
            continue
        finished = record.get("finished_at")
        age = (PRESSURE_AGE if pressure else EPHEMERAL_AGE) if finished else INTERRUPTED_AGE
        at = finished or record.get("created_at")
        if not expired(at, now, age) or busy(path, paths):
            continue
        snapshot = tree(path, sockets if record["kind"] == "smoke" else None)
        if snapshot is None or any(now - item[6] / 1e9 < age for item in snapshot.values()):
            continue
        # An interrupted receipt write might still be in flight. A later successful writer
        # replaces it; retention never guesses at its contents.
        if present(receipt.with_name(receipt.name + ".part")):
            continue
        try:
            with reading(receipt) as fd:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            continue
        candidates.append({"action": "remove", "kind": record["kind"], "path": str(path),
                           "receipt": str(receipt), "snapshot": snapshot,
                           "receipt_identity": fingerprint(receipt)})
    return candidates


def remove_ephemeral(item):
    """Revalidate under the writer's lease; a stale dry-run plan cannot authorize deletion."""
    path, receipt = Path(item["path"]), Path(item["receipt"])
    with reading(receipt) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Scan before revalidating metadata so a writer flushing and closing mid-scan
        # is still caught by the receipt and tree checks below.
        paths = process_paths(own_locks=(receipt,))
        if (busy(path, paths) or busy(receipt, paths)
                or fingerprint(receipt) != item["receipt_identity"]
                or tree(path, unix_sockets() if item["kind"] == "smoke" else None) != item["snapshot"]
                or writer_active(read_json(receipt) or {})):
            return False
        if path.is_dir():
            shutil.rmtree(path)       # fd-based rmtree does not follow swapped directory links
        else:
            path.unlink()
            receipt.unlink()
    return True


def remove(path, directory=False, ignore_errors=False):
    """Delete an entry after the caller revalidates it; directory removal never follows links."""
    if directory:
        shutil.rmtree(path, ignore_errors=ignore_errors)
    else:
        path.unlink()


# A writer can wait until after collection to write its first byte.
_IN_OPEN = 0x20
_FILE_ACTIVITY = _IN_OPEN | 0xe  # IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE


def _watch_tmp_opens(stack, libc, parent, name):
    """Watch just this name during process and age checks without requiring file read access."""
    import struct
    if not hasattr(libc, "inotify_init1"):
        return None
    queue = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if queue < 0:
        return None
    stack.callback(os.close, queue)
    watch = libc.inotify_add_watch(queue, f"/proc/self/fd/{parent}".encode(), _IN_OPEN)
    if watch < 0:
        return None

    def unopened():
        # The final watch is armed. Stop queuing sibling opens and require the
        # IN_IGNORED marker so a lost watch or queue overflow cannot look idle.
        if libc.inotify_rm_watch(queue, watch):
            return False
        event = struct.Struct("iIII")
        while True:
            try:
                events = os.read(queue, 4096)
            except BlockingIOError:
                return False
            offset = 0
            while offset < len(events):
                _, mask, _, size = event.unpack_from(events, offset)
                offset += event.size
                if mask == 0x8000:
                    return True
                if not mask & _IN_OPEN or events[offset:offset + size].rstrip(b"\0") == name:
                    return False
                offset += size

    return unopened


def rename_noreplace(parent, source, target):
    """Claim a name or put it back without overwriting a concurrent publication."""
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS), source, None, target)
    if libc.renameat2(parent, os.fsencode(source), parent, os.fsencode(target), 1):  # RENAME_NOREPLACE
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), source, None, target)


def claim_move(parent, source, target, *, restoring=False):
    """Move a claimed entry aside or restore it, falling back when RENAME_NOREPLACE is absent."""
    try:
        return rename_noreplace(parent, source, target)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise

    # Hard links keep a second restore safe. Directories cannot be linked, so
    # check for an occupied name first and let rename refuse a nonempty one.
    if restoring and not stat.S_ISDIR(os.lstat(source, dir_fd=parent).st_mode):
        os.link(source, target, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
        os.unlink(source, dir_fd=parent)
        return
    try:
        os.lstat(target, dir_fd=parent)
    except FileNotFoundError:
        return os.replace(source, target, src_dir_fd=parent, dst_dir_fd=parent)
    raise FileExistsError(target)


def remove_tmp_file(path, expected, *, guard=None, check=None):
    """Claim the name before unlinking so a publisher can reuse it at any time."""
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2") or not hasattr(os, "O_PATH"):
        return False

    def matches():
        return (_stat_fingerprint(os.lstat(path.name, dir_fd=parent)) == expected
                and _stat_fingerprint(os.fstat(fd)) == expected)

    def open_entry(target, flags, dir_fd=None):
        try:
            return os.open(target, flags) if dir_fd is None else os.open(target, flags, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                return None
            raise

    private = ".ak-gc-" + os.urandom(16).hex()
    parent = open_entry(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    if parent is None:
        return False
    with _closing(lambda: os.close(parent)), ExitStack() as stack:
        readable = expected[2] & stat.S_IRUSR
        unopened = None
        if not readable and check is not None:
            # Fingerprints still cover metadata changes until the rename.
            unopened = _watch_tmp_opens(stack, libc, parent, os.fsencode(path.name))
            if unopened is None or not check():
                return False
            check = None
        fd = open_entry(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        if fd is None:
            return False
        # Rename changes ctime. Watch across it, including IN_MOVE_SELF on the parent.
        # Only watch siblings too when inotify lacks read permission on the file.
        if readable:
            watches = (fd, _FILE_ACTIVITY), (parent, 0x800)
        else:
            watches = ((parent, 0x800 | _FILE_ACTIVITY),)
        with _closing(lambda: None if fd is None else os.close(fd)), _quiet_watches(*watches) as quiet:
            if quiet is None or (unopened is not None and not unopened()):
                return False
            if check is not None:
                # Confirm the watch sits on the planned inode, then close fd before
                # process inspection so our own O_PATH descriptor does not look busy.
                if (os.readlink(f"/proc/self/fd/{fd}") != str(path)
                        or _stat_fingerprint(os.fstat(fd)) != expected):
                    return False
                closing, fd = fd, None
                os.close(closing)
                if not check() or not quiet(False):
                    return False
                fd = open_entry(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
                if fd is None:
                    return False
            if (os.readlink(f"/proc/self/fd/{fd}") != str(path)
                    or fingerprint(path) != expected):
                return False
            if not (guard(matches) if guard else matches()) or (check is not None and not quiet(False)):
                return False
            rename_noreplace(parent, path.name, private)
            removed = False
            try:
                # The open descriptor prevents reuse of the checked inode.
                claimed = _stat_fingerprint(os.lstat(private, dir_fd=parent))
                if claimed[:-1] != expected[:-1] or (guard and not guard()) or not quiet():
                    return False
                os.unlink(private, dir_fd=parent)
                removed = True
            finally:
                if not removed:
                    rename_noreplace(parent, private, path.name)
            return not present(path)


def stale_sandbox(path, now, paths):
    """Whether `path` is a day-old `smoke-*` sandbox under `~/.agentkit/tmp` nobody holds."""
    path = Path(path)
    if (path.parent != config.TMP or not path.name.startswith("smoke-")
            or not safe(path) or not path.is_dir()):
        return False
    record = read_json(marker(path)) or {}
    if record.get("pid") is not None and writer_active(record):
        return False
    try:
        at = record.get("finished_at") or record.get("created_at") or path.lstat().st_mtime
    except OSError:
        return False
    return expired(at, now, EPHEMERAL_AGE) and not busy(path, paths)


def stale_sandboxes(now, paths):
    """`smoke-*` a day old, on the name and the age alone: what `ak run gc` takes.

    `ephemeral_plan` proves a sandbox before it takes it, and a suite's sandbox fails
    that proof on one hard link or foreign file inside it: 598 of 641 sat on the host
    that way.  Here the name is enough, once the rest holds -- under ~/.agentkit/tmp,
    owned, no symlink, its writer gone and nobody in it, and a day since the suite
    signed off, or since it began, or since the directory was written, whichever the
    receipt can say.
    """
    return [{"action": "remove", "kind": "smoke-sandbox", "path": str(path)}
            for path in children(config.TMP) if stale_sandbox(path, now, paths)]


def gone_path(value):
    """Does that string name a place inside a `~/.agentkit/tmp/smoke-*` sandbox or a
    `~/.agentkit/wt/*` checkout, and is that sandbox or checkout gone?"""
    if not isinstance(value, str) or not value.startswith("/"):
        return False
    path = Path(value)
    if ".." in path.parts:
        return False
    for root, prefix in ((config.TMP, "smoke-"), (config.WT, "")):
        if root in path.parents:
            top = root / path.relative_to(root).parts[0]
            return top.name.startswith(prefix) and not present(top)
    return False


def strings(value):
    """Every string inside a parsed JSON or TOML value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


JSON_SPACE = re.compile(r"[ \t\n\r]*")
TOML_BLANK = re.compile(r"[ \t]*")
TOML_GAP = re.compile(r"(?:[ \t\r\n]|#[^\n]*)*")
TOML_LINE = re.compile(r"[ \t]*(?:#[^\n]*)?\r?\n?")
TOML_KEY = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\'|[A-Za-z0-9_-]+')
TOML_STRING = re.compile(r'"""(?:[^"\\]|\\.|"(?!""))*""""{0,2}'
                         r"|'''(?:[^']|'(?!''))*''''{0,2}"
                         r'|"(?:[^"\\\n]|\\.)*"|\'[^\'\n]*\'', re.S)
TOML_SCALAR = re.compile(r"[^\s,\]}#]+(?: [0-9]{2}:[^\s,\]}#]*)?")


def cut(members, doomed, opening, closing):
    """The spans that take the doomed members out of the `{...}` between `opening` and
    `closing`, commas and all: a member with what follows it up to the next one, the last
    with what precedes it from the one kept before.  Taking every member leaves `{}`."""
    if not doomed:
        return []
    if len(doomed) == len(members):
        return [(opening + 1, closing)]
    spans = []
    for n, (_, start, end, _) in enumerate(members):
        if n in doomed:
            spans.append((start, members[n + 1][1]) if n + 1 < len(members)
                         else (members[max(set(range(n)) - doomed)][2], end))
    return spans


def splice(raw, spans):
    """`raw` less those character spans, overlapping ones taken once."""
    kept, at = [], 0
    for start, end in sorted(spans):
        kept.append(raw[at:max(at, start)])
        at = max(at, end)
    return "".join(kept) + raw[at:]


def json_members(raw, i):
    """([(key, start, end, value)], closing) of the JSON object whose `{` is at raw[i]: each
    member from its key's quote to the end of its value, and where that value starts."""
    decoder, members = json.JSONDecoder(), []
    i = JSON_SPACE.match(raw, i + 1).end()
    while raw[i] != "}":
        key, colon = json.decoder.scanstring(raw, i + 1)
        value = JSON_SPACE.match(raw, JSON_SPACE.match(raw, colon).end() + 1).end()
        end = decoder.raw_decode(raw, value)[1]
        members.append((key, i, end, value))
        i = JSON_SPACE.match(raw, end).end()
        if raw[i] == ",":
            i = JSON_SPACE.match(raw, i + 1).end()
    return members, i


def toml_key(raw, i):
    """(key, end) of the dotted TOML key at raw[i], each part read by tomllib itself."""
    parts = []
    while (match := TOML_KEY.match(raw, i)):
        parts.append(next(iter(tomllib.loads(match.group(0) + " = 0"))))
        i = TOML_BLANK.match(raw, match.end()).end()
        if not raw.startswith(".", i):
            return tuple(parts), i
        i = TOML_BLANK.match(raw, i + 1).end()
    raise ValueError(f"no TOML key at offset {i}")


def toml_value_end(raw, i):
    """Where the TOML value at raw[i] ends: a string of any quoting, an array over any
    number of lines, an inline table, or a bare scalar."""
    if (match := TOML_STRING.match(raw, i)):
        return match.end()
    if raw.startswith("[", i):
        i = TOML_GAP.match(raw, i + 1).end()
        while not raw.startswith("]", i):
            i = TOML_GAP.match(raw, toml_value_end(raw, i)).end()
            if raw.startswith(",", i):
                i = TOML_GAP.match(raw, i + 1).end()
            elif not raw.startswith("]", i):
                raise ValueError(f"no TOML array end at offset {i}")
        return i + 1
    if raw.startswith("{", i):
        return toml_inline(raw, i)[1] + 1
    if (match := TOML_SCALAR.match(raw, i)):
        return match.end()
    raise ValueError(f"no TOML value at offset {i}")


def toml_inline(raw, i):
    """([(key, start, end, value)], closing) of the inline table whose `{` is at raw[i]."""
    members = []
    i = TOML_GAP.match(raw, i + 1).end()
    while not raw.startswith("}", i):
        key, j = toml_key(raw, i)
        if not raw.startswith("=", j):
            raise ValueError(f"no `=` at offset {j}")
        value = TOML_BLANK.match(raw, j + 1).end()
        end = toml_value_end(raw, value)
        members.append((key, i, end, value))
        i = TOML_GAP.match(raw, end).end()
        if raw.startswith(",", i):
            i = TOML_GAP.match(raw, i + 1).end()
        elif not raw.startswith("}", i):
            raise ValueError(f"no inline table end at offset {i}")
    return members, i


def toml_statements(raw):
    """Every statement of a TOML document in order, as (kind, key, start, end, value): a
    `header` (its key None for an array of tables), a `pair`, or a `note` -- a blank or a
    comment line.  Each runs from its line's start to past its newline."""
    found, i = [], 0
    while i < len(raw):
        j, key, value = TOML_BLANK.match(raw, i).end(), None, None
        if raw.startswith("[", j):
            array = raw.startswith("[[", j)
            key, j = toml_key(raw, TOML_BLANK.match(raw, j + 1 + array).end())
            if not raw.startswith("]]" if array else "]", j):
                raise ValueError(f"no header end at offset {j}")
            kind, j, key = "header", j + 1 + array, None if array else key
        elif j == len(raw) or raw[j] in "#\r\n":
            kind = "note"
        else:
            key, j = toml_key(raw, j)
            if not raw.startswith("=", j):
                raise ValueError(f"no `=` at offset {j}")
            value = TOML_BLANK.match(raw, j + 1).end()
            kind, j = "pair", toml_value_end(raw, value)
        end = TOML_LINE.match(raw, j).end()
        if end <= i or (end < len(raw) and raw[end - 1] != "\n"):
            raise ValueError(f"no line end at offset {end}")
        found.append((kind, key, i, end, value))
        i = end
    return found


def toml_inline_cut(raw, opening, parent, stale):
    """The spans that take stale entries out of an inline table under key `parent`."""
    members, closing = toml_inline(raw, opening)
    doomed = {n for n, (key, *_) in enumerate(members) if (parent + key)[:2] in stale}
    spans = cut(members, doomed, opening, closing)
    for n, (key, _, _, value) in enumerate(members):
        if n not in doomed and len(parent + key) < 2 and raw.startswith("{", value):
            spans += toml_inline_cut(raw, value, parent + key, stale)
    return spans


def toml_pruned(raw, trust, mcp):
    """(text, trust entries, MCP servers) of a TOML harness config without its stale entries:
    the directories under table `trust` and the servers under table `mcp` that name a gone
    sandbox or checkout.

    Text, not a TOML writer: the harness, install.sh and `ak browser` all own keys there, and
    a round trip would lose their comments and their order.  An entry goes however it was
    written: a `[<trust>."<dir>"]` table from its header to its last key -- comments after
    that belong to what follows, like the agentkit block's end marker -- a key line under
    `[<trust>]`, or a member of an inline table.  The result must parse to exactly the old
    file less those entries, or it is None.
    """
    data = tomllib.loads(raw)
    stale = set()
    for section, test in ((trust, lambda key, _: gone_path(key)),
                          (mcp, lambda _, entry: any(map(gone_path, strings(entry))))):
        entries = data.get(section)
        if isinstance(entries, dict):
            stale |= {(section, key) for key, entry in entries.items() if test(key, entry)}
    statements, spans, table = toml_statements(raw), [], ()
    for n, (kind, key, start, end, value) in enumerate(statements):
        if kind == "header":
            table = key
            if key is None or key[:2] not in stale:
                continue
            body = []
            for statement in statements[n + 1:]:
                if statement[0] == "header":
                    break
                body.append(statement)
            last = max((m for m, statement in enumerate(body) if statement[0] == "pair"),
                       default=-1)
            note = next((statement for statement in body[last + 1:]
                         if raw[statement[2]:statement[3]].lstrip().startswith("#")), None)
            spans.append((start, note[2] if note else body[-1][3] if body else end))
        elif kind == "pair" and table is not None:
            path = table + key
            if len(table) < 2 and path[:2] in stale:
                spans.append((start, end))
            elif len(path) < 2 and raw.startswith("{", value):
                spans += toml_inline_cut(raw, value, path, stale)
    text = splice(raw, spans)
    result, expected = tomllib.loads(text), dict(data)
    for section in (trust, mcp):
        if isinstance(data.get(section), dict):
            kept = {k: v for k, v in data[section].items() if (section, k) not in stale}
            if kept or section in result:
                expected[section] = kept
            else:
                del expected[section]
    if result != expected:
        return None
    return (text, sum(section == trust for section, _ in stale),
            sum(section == mcp for section, _ in stale))


def json_pruned(raw, trust, mcp):
    """(text, trust entries, MCP servers) of a JSON harness config without its stale entries,
    as `toml_pruned` takes them.

    The members go from the text itself, commas and all, so every other byte stays as the
    harness wrote it, whatever the layout; the result must parse to exactly the old
    document less those members, or it is None.
    """
    data = json.loads(raw)
    if not isinstance(data, dict):
        return None
    top, spans, counts = json_members(raw, JSON_SPACE.match(raw).end())[0], [], []
    for section, test in ((trust, lambda key, _: gone_path(key)),
                          (mcp, lambda _, entry: any(map(gone_path, strings(entry))))):
        entries = data.get(section)
        stale = {key for key, entry in entries.items() if test(key, entry)} \
            if isinstance(entries, dict) else set()
        for key, _, _, value in top:
            if key == section and raw[value] == "{":
                members, closing = json_members(raw, value)
                spans += cut(members, {n for n, member in enumerate(members)
                                       if member[0] in stale}, value, closing)
        for key in stale:
            del entries[key]
        counts.append(len(stale))
    text = splice(raw, spans)
    return (text, *counts) if json.loads(text) == data else None


def harness_files():
    """{file: (trust table, MCP table)} for every harness whose plugin says where it keeps
    the trust and MCP entries agentkit writes (`config_entries`)."""
    return {entries["file"]: (entries["trust"], entries["mcp"])
            for entries in harness.config_entries()}


def harness_pruned(path):
    """(identity, text, trust entries, MCP servers) of that harness file less every entry
    naming a gone smoke sandbox or checkout; None when there is none, or the file is a link,
    not ours, or does not parse -- a file this cannot read is left alone."""
    tables = harness_files().get(Path(path))
    prune = {".json": json_pruned, ".toml": toml_pruned}.get(Path(path).suffix)
    if tables is None or prune is None or not safe(path) or not Path(path).is_file():
        return None
    try:
        identity = fingerprint(Path(path))
        pruned = prune(read_bytes(path).decode("utf-8"), *tables)
    except (OSError, UnicodeDecodeError, ValueError, IndexError, RecursionError):
        return None
    return (identity, *pruned) if pruned and (pruned[1] or pruned[2]) else None


def harness_plan():
    found = []
    for path in harness_files():
        pruned = harness_pruned(path)
        if pruned:
            found.append({"action": "prune", "kind": "harness-entries", "path": str(path),
                          "why": f"{pruned[2]} trust entries and {pruned[3]} MCP servers "
                                 "name a gone smoke sandbox or checkout"})
    return found


def prune_harness(path):
    """Rewrite that harness file without its stale entries: atomically, with its own mode,
    and never over a write the harness made since it was read."""
    path = Path(path)
    pruned = harness_pruned(path)
    if not pruned:
        return False
    identity, text = pruned[:2]
    mode = stat.S_IMODE(identity[2])
    part = path.with_name(f".{path.name}.agentkit-gc")
    part.unlink(missing_ok=True)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(text)
            output.flush()
            # os.open applies umask; restore the original file's exact mode before replacing it.
            os.fchmod(output.fileno(), mode)
            os.fsync(output.fileno())
        with config.harness_lock(path):
            if fingerprint(path) != identity:
                part.unlink()
                return False
            part.replace(path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return True


def settle(path, passed):
    """The smoke suite's own sandbox at its end: gone when it passed, else kept alone.

    A passed suite has nothing left to show, and its sandbox goes with it.  A failed
    one keeps its sandbox for whoever reads the failure and takes every older sibling
    whose suite signed off, so at most one failed sandbox stays, the newest.  A sibling
    with no receipt, or one not signed off, is left for `ak run gc` and its day: a suite
    in a box's own pid namespace sees every writer outside it as gone, and would take
    suites still running.  The receipt is signed off first either way.
    """
    path = Path(path)
    finish(path)
    if path.parent != config.TMP or not path.name.startswith("smoke-") or not safe(path):
        return False
    try:
        if passed:
            shutil.rmtree(path)
            return True
        for sibling in children(config.TMP):
            if (sibling.name >= path.name or not sibling.name.startswith("smoke-")
                    or not safe(sibling) or not sibling.is_dir()):
                continue
            record = read_json(marker(sibling))
            if not record or not record.get("finished_at"):
                continue
            shutil.rmtree(sibling)
    except OSError:
        return False
    return True


def _matches_log(plain, archive):
    # Compare each block before asking for more: a truncated stream can still
    # contain different bytes. Leave the source offset ready for compression.
    offset = 0
    with closed_stream.gzip_reader(archive) as decoded:
        while chunk := decoded.read1(64 * 1024):
            if os.pread(plain, len(chunk), offset) != chunk:
                return False
            offset += len(chunk)
    return offset == os.fstat(plain).st_size


def _same_contents(plain, packed):
    try:
        with os.fdopen(packed, "rb", closefd=False) as archive:
            return _matches_log(plain, archive)
    except (EOFError, zlib.error):
        return False


ARCHIVE_CLAIM_SUFFIX = ".agentkit-gc"


def archive_claim(path):
    """Predictable staging name used briefly while verifying a log before unlink."""
    path = Path(path)
    return path.with_name(f".{path.name}{ARCHIVE_CLAIM_SUFFIX}")


def claim_source(path):
    """Original log path for an interrupted archive claim, or None."""
    path = Path(path)
    if path.name.startswith(".") and path.name.endswith(ARCHIVE_CLAIM_SUFFIX):
        name = path.name[1:-len(ARCHIVE_CLAIM_SUFFIX)]
        if name and not name.startswith("."):
            return path.with_name(name)
    return None


def same_archive(path, dest=None):
    """A crash after archive publication may leave two identical copies; neither is guessed."""
    dest = Path(dest) if dest is not None else path.with_name(path.name + ".gz")
    try:
        with reading(path) as plain, reading(dest) as packed:
            return _same_contents(plain, packed)
    except OSError:
        return False


TMPFILE_UNSUPPORTED = frozenset({
    errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", errno.EOPNOTSUPP), errno.EISDIR, errno.EINVAL,
})
# Check builtin dir_fd/follow_symlinks support once so patched os calls in tests still exercise it.
_DIR_FD_LINK_CAPABLE = ({os.open, os.link, os.stat, os.unlink} <= os.supports_dir_fd
                        and {os.link, os.stat} <= os.supports_follow_symlinks)


def _supports_anonymous():
    return bool(_DIR_FD_LINK_CAPABLE and getattr(os, "O_TMPFILE", 0)
                and os.path.isdir("/proc/self/fd"))


@contextmanager
def _anonymous_output(parent):
    """Create an unlinked output file in `parent`, or yield None when unsupported here."""
    try:
        fd = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o666, dir_fd=parent)
    except OSError as exc:
        if exc.errno in TMPFILE_UNSUPPORTED:
            yield None
            return
        raise
    with _closing(lambda: os.close(fd)):
        yield fd


def _source_matches(path, expected, parent, fd):
    try:
        if any(stat.S_ISLNK(ancestor.lstat().st_mode) for ancestor in reversed(path.parents)):
            return False
        return (fingerprint(path) == expected
                and _stat_fingerprint(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) == expected
                and _stat_fingerprint(os.fstat(fd)) == expected)
    except (FileNotFoundError, NotADirectoryError):
        return False


# Also watch IN_DELETE_SELF | IN_MOVE_SELF and directory entry events (MOVED_FROM/TO, CREATE, DELETE).
_ARCHIVE_FILE_WATCH = _FILE_ACTIVITY | 0xc00
_ARCHIVE_DIR_WATCH = _ARCHIVE_FILE_WATCH | 0x3c0


@contextmanager
def _quiet_watches(*targets):
    """Arm oneshot inotify watches on open descriptors; yield a check that all stayed armed."""
    libc = ctypes.CDLL(None)
    if not hasattr(libc, "inotify_init1"):
        yield None
        return
    queue = libc.inotify_init1(os.O_CLOEXEC)
    if queue < 0:
        yield None
        return
    with _closing(lambda: os.close(queue)):
        watches = [libc.inotify_add_watch(queue, f"/proc/self/fd/{fd}".encode(),
                                          ctypes.c_uint32(0x80000000 | events))
                   for fd, events in targets]
        if any(watch < 0 for watch in watches):
            yield None
            return
        def quiet(disarm=True):
            if disarm:
                return all(libc.inotify_rm_watch(queue, watch) == 0 for watch in watches)
            events = select.poll()
            events.register(queue, select.POLLIN)
            return not events.poll(0)

        # Test each watch itself so a full event queue cannot mask a removed oneshot watch.
        yield quiet


def _finish_archive(path, expected, parent, fd, dest, archive_fd, published, *,
                    leases=(), claimed=False):
    # Keep both files open through the sync so their inodes cannot be reused.
    # Keep oneshot inotify watches armed across sync and validation, removing the
    # parent directory watch last so mutations during validation fail before claim.
    identity = _stat_fingerprint(published)

    def leased():
        return all(fcntl.fcntl(file, fcntl.F_GETLEASE) == fcntl.F_RDLCK for file in leases)

    def dest_unchanged():
        try:
            info = os.stat(dest.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return False
        return info.st_nlink == 1 and _stat_fingerprint(info) == identity

    def unchanged():
        return dest_unchanged() and _source_matches(path, expected, parent, fd) and leased()

    with _quiet_watches((fd, _ARCHIVE_FILE_WATCH), (archive_fd, _ARCHIVE_FILE_WATCH),
                        (parent, _ARCHIVE_DIR_WATCH)) as quiet:
        if quiet is None or not unchanged():
            return False
        os.fsync(parent)                   # an earlier publication may have failed here
        if (not unchanged()
                or _stat_fingerprint(os.fstat(fd)) != expected
                or _stat_fingerprint(os.fstat(archive_fd)) != identity
                or not leased()):
            return False
        if claimed:
            if not quiet() or not leased():
                return False
            try:
                os.unlink(path.name, dir_fd=parent)
            except FileNotFoundError:
                return False
            return True
        private = archive_claim(path).name
        try:
            os.lstat(private, dir_fd=parent)
        except FileNotFoundError:
            pass
        else:
            return False
        # Claim path.name under a predictable private name before unlinking so a
        # log rotated after quiet() disarms is never deleted by name and GC can
        # recover an interrupted claim; arm the claim watches first so archive or
        # source mutations cannot slip between them.
        with _quiet_watches((parent, 0xc00), (fd, _FILE_ACTIVITY | 0x400),
                            (archive_fd, _ARCHIVE_FILE_WATCH)) as claim_quiet:
            if claim_quiet is None or not quiet() or not leased():
                return False
            restored = False
            try:
                try:
                    claim_move(parent, path.name, private)
                except (FileNotFoundError, FileExistsError):
                    restored = True
                    return False
                except OSError:
                    restored = True
                    raise
                # Rename updates ctime; compare everything else while fd pins the inode.
                info = _stat_fingerprint(os.lstat(private, dir_fd=parent))
                if (info[:-1] != expected[:-1]
                        or _stat_fingerprint(os.fstat(fd)) != info
                        or not dest_unchanged()
                        or _stat_fingerprint(os.fstat(archive_fd)) != identity
                        or not leased()
                        or not claim_quiet()):
                    return False
                os.unlink(private, dir_fd=parent)
                restored = True
                return True
            except FileNotFoundError:
                return False
            finally:
                if not restored:
                    # A stop can arrive as the claim returns; never clobber a newer
                    # log or mask a primary exception.
                    with suppress(OSError, MemoryError):
                        claim_move(parent, private, path.name, restoring=True)


def _archive_data(info):
    # Linking the anonymous file changes its link count and ctime.
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_size, info.st_mtime_ns)


def _compress_anonymous(path, expected, dest):
    if not _supports_anonymous():
        return None
    # O_TMPFILE lives on the target filesystem with no directory entry, so any crash or
    # failure before publication reclaims its blocks when the last descriptor closes.
    with reading(path.parent, directory=True) as parent, reading(path) as fd:
        # A writable mapping can rewrite already-read bytes without updating stat metadata.
        try:
            _lease(fd, fcntl.F_RDLCK)
        except BlockingIOError:
            return False
        with _anonymous_output(parent) as out_fd:
            if out_fd is None:
                return None
            with os.fdopen(fd, "rb", closefd=False) as source:
                output = os.fdopen(out_fd, "wb", closefd=False)
                with _closing(output.close):
                    packed = gzip.GzipFile(filename=path.name, mode="wb", fileobj=output, mtime=0)
                    with _closing(packed.close):
                        shutil.copyfileobj(source, packed)
                    output.flush()
            os.fsync(out_fd)
            if (not _source_matches(path, expected, parent, fd)
                    or fcntl.fcntl(fd, fcntl.F_GETLEASE) != fcntl.F_RDLCK):
                return False
            before = _archive_data(os.fstat(out_fd))
            os.link(f"/proc/self/fd/{out_fd}", dest.name, dst_dir_fd=parent, follow_symlinks=True)
            published = os.fstat(out_fd)
            if _archive_data(published) != before:
                return False
            return _finish_archive(path, expected, parent, fd, dest, out_fd, published, leases=(fd,))


def _lease(fd, kind):
    # SIGURG is ignored by default, so a lease break won't terminate GC with SIGIO.
    fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
    fcntl.fcntl(fd, fcntl.F_SETLEASE, kind)


def _finish_named_archive(path, expected, dest, *, claimed=False):
    # A named partial can be replaced or rewritten before we first inspect the published file.
    if not safe(dest):
        return False
    with reading(path.parent, directory=True) as parent, reading(path) as fd, reading(dest) as packed:
        published = os.fstat(packed)
        if (not stat.S_ISREG(published.st_mode) or published.st_uid != os.getuid()
                or published.st_nlink != 1):
            return False
        # A mapping can rewrite already compared bytes without changing timestamps.
        # Lease both files until close and check for breaks around fsync.
        leases = fd, packed
        try:
            for file in leases:
                _lease(file, fcntl.F_RDLCK)
        except BlockingIOError:
            return False
        if not _same_contents(fd, packed):
            return False
        return _finish_archive(path, expected, parent, fd, dest, packed, published,
                               leases=leases, claimed=claimed)


def _recover_archive_claim(claim, expected):
    """Finish or restore an interrupted archive claim without overwriting a newer log."""
    source = claim_source(claim)
    if (source is None or not safe(claim) or not stat.S_ISREG(expected[2])
            or fingerprint(claim) != expected):
        return False
    dest = source.with_name(source.name + ".gz")
    if not present(dest):
        return False
    if _finish_named_archive(claim, expected, dest, claimed=True):
        return True
    if present(source):
        return False
    with reading(claim.parent, directory=True) as parent, reading(claim) as fd:
        if not _source_matches(claim, expected, parent, fd):
            return False
        try:
            claim_move(parent, claim.name, source.name, restoring=True)
        except (FileExistsError, FileNotFoundError):
            return False
    return True


def _write_leased(fd):
    # A break already reports the lease it is being reduced to, before the kernel removes it.
    return fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK


class _PartWriter(io.FileIO):
    # A fork inherits the lease and can even overwrite bytes without moving the
    # offset. Record just the bytes accepted by the kernel, including short writes.
    def __init__(self, fd):
        super().__init__(fd, "wb", closefd=False)
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, data):
        # None means "would block" to BufferedWriter, which raises BlockingIOError.
        count = super().write(data) if _write_leased(self.fileno()) else None
        if count:
            self.digest.update(memoryview(data)[:count])
            self.size += count
        return count

    def reclaim(self, parent, part, writer, info):
        expected = _stat_fingerprint(info)
        fd = writer.fileno()
        if info.st_size != self.size or not _checked_part(parent, part, fd, expected):
            return
        # A duplicate or mapping shares the original lease. Keep the inode pinned
        # across opens, then require a fresh lease that excludes both during readback.
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
        with _open_part(parent, part, "r+") as check:
            writer.close()
            fd = check.fileno()
            if _stat_fingerprint(os.fstat(fd)) != expected:
                return
            _lease(fd, fcntl.F_WRLCK)
            if (hashlib.file_digest(check, "sha256").digest() == self.digest.digest()
                    and _checked_part(parent, part, fd, expected)):
                os.ftruncate(fd, 0)


def _open_part(parent, part, mode):
    def opener(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME, 0o666, dir_fd=parent)
    return io.FileIO(part.name, mode, opener=opener)


def _checked_part(parent, part, fd, expected):
    # Hard links do not break a lease. Check the name and link count last.
    if not _write_leased(fd):
        return None
    identity = _stat_fingerprint(os.stat(part.name, dir_fd=parent, follow_symlinks=False))
    info = os.fstat(fd)
    if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and (expected is None or identity == expected) and _stat_fingerprint(info) == identity):
        return info


def _reusable_part(plain, writer, size):
    try:
        return _matches_log(plain, writer)
    except EOFError:
        # All decoded bytes matched and the compressor stopped mid-stream.
        return writer.tell() == size
    except zlib.error:
        # Legacy fragments have no gzip signature. Keep damaged gzip data.
        header = os.pread(writer.fileno(), 2, 0)
        return len(header) == 2 and header != b"\x1f\x8b"


def _publish_named(path, expected, parent, source, part, dest, previous):
    # Even opening a partial breaks its lease: first be sure this is the source's directory.
    if not _source_matches(path, expected, parent, source.fileno()):
        return False
    try:
        writer = _open_part(parent, part, "x" if previous is None else "r+")
    except (FileExistsError, BlockingIOError):
        return False
    with _closing(writer.close):
        fd = writer.fileno()
        try:
            _lease(fd, fcntl.F_WRLCK)
        except BlockingIOError:
            return False
        info = _checked_part(parent, part, fd, previous)
        if info is None or (previous is None and info.st_size):
            return False
        if info.st_size:
            if not _reusable_part(source.fileno(), writer, info.st_size):
                return False
            writer.seek(0)
            if (not _source_matches(path, expected, parent, source.fileno())
                    or fcntl.fcntl(source.fileno(), fcntl.F_GETLEASE) != fcntl.F_RDLCK
                    or not _checked_part(parent, part, fd, previous)):
                return False
            os.ftruncate(fd, 0)
        fcntl.fcntl(source.fileno(), fcntl.F_SETLEASE, fcntl.F_UNLCK)

        before_sync = None
        raw = _PartWriter(fd)
        try:
            output = io.BufferedWriter(raw)
            with _closing(output.close):
                packed = gzip.GzipFile(filename=path.name, mode="wb", fileobj=output, mtime=0)
                with _closing(packed.close):
                    shutil.copyfileobj(source, packed)
                output.flush()
            before_sync = os.fstat(fd)
            os.fsync(fd)
            # Anything else now under either name stays; a later pass reuses our own partial.
            if (not _source_matches(path, expected, parent, source.fileno())
                    or not _checked_part(parent, part, fd, None)):
                return False
            # One rename: an interruption never leaves two names for one archive.
            rename_noreplace(parent, part.name, dest.name)
        except BlockingIOError:
            return False                # another opener broke the lease: the partial is theirs
        except OSError:
            # Close both buffers before truncation so neither can put the bytes back.
            with suppress(OSError, MemoryError):
                raw.reclaim(parent, part, writer, before_sync or os.fstat(fd))
            raise
        return True


def compress(path, expected):
    """Lossless log archival, with an atomic destination and restartable interrupted writes."""
    if not safe(path) or fingerprint(path) != expected:
        return False
    if claim_source(path) is not None:
        return _recover_archive_claim(path, expected)
    dest, part = path.with_name(path.name + ".gz"), path.with_name(path.name + ".gz.part")
    if dest.is_symlink() or part.is_symlink() or present(archive_claim(path)):
        return False
    if present(dest):
        return _finish_named_archive(path, expected, dest)
    previous = None
    with suppress(FileNotFoundError):
        previous = fingerprint(part)
    if previous is None:
        done = _compress_anonymous(path, expected, dest)
        if done is not None:
            return done
    elif not safe(part):
        return False
    with reading(path.parent, directory=True) as parent, reading(path) as fd:
        # Named compression requires leases both to guard .part and to finish publication.
        # Probe on the source before creating a fresh .part on a filesystem without them.
        try:
            _lease(fd, fcntl.F_RDLCK)
        except BlockingIOError:
            return False
        with os.fdopen(fd, "rb", closefd=False) as source:
            if not _publish_named(path, expected, parent, source, part, dest, previous):
                return False
    return _finish_named_archive(path, expected, dest)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["collect"]:
        from . import gc, gitcall, owner
        owner.mark("background cleanup")   # `gc.schedule_gc` starts it unmarked
        gc.gc(gitcall.tell, automatic=True)
    elif sys.argv[1] == "begin":
        begin(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]))
    elif sys.argv[1] == "finish":
        finish(Path(sys.argv[2]))
    elif sys.argv[1] == "settle":
        settle(Path(sys.argv[2]), sys.argv[3] == "0")
    else:
        raise SystemExit(2)
