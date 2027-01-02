"""Whether a project's installed tree still holds exactly what it held before.

Hidden here: how a tree is walked and read, which entries count as evidence, and how much work
one comparison may cost.  Times and sizes alone are no evidence: a write through a shared memory
map, or a second one within a clock tick, can leave them as they were, so every file is read.
Nothing is assumed about what the files do.
"""

import hashlib
import os
import stat

# A real installation held 915 MiB in 19,505 files: room for two of them.  A larger one declines.
_MAX_BYTES = 2 * 1024**3
_MAX_ENTRIES = 100_000
_CHUNK = 1024 * 1024


def _need(held):
    if not held:
        raise OSError("no evidence of what this tree holds")


def _fields(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _digest(path, fields, size):
    """The digest of the regular file `fields` describes, if it stays that file while read."""
    # One swapped for a pipe since must not block.
    with open(path, "rb", buffering=0, opener=lambda name, flags: os.open(
            name, flags | os.O_NONBLOCK | os.O_NOCTTY)) as file:
        _need(_fields(os.fstat(file.fileno())) == fields)
        digest = hashlib.sha256()
        while size:
            chunk = file.read(min(size, _CHUNK))
            _need(chunk)
            size -= len(chunk)
            digest.update(chunk)
        # A kernel file says it is empty and is not.
        _need(file.read(1) == b"" and _fields(os.fstat(file.fileno())) == fields)
    return digest.digest()


def contents(venv):
    """A fingerprint of everything installed in the directory `venv`, or None where any of it
    cannot be known.  Two equal ones mean the tree held the same both times."""
    whole = hashlib.sha256()
    left, entries = _MAX_BYTES, 0
    digests = {}        # by file, as many names can lead to one
    try:
        info = os.lstat(venv)
        _need(stat.S_ISDIR(info.st_mode))
        whole.update(repr(_fields(info)).encode())
        # A list, not recursion: the system's own path limit then ends a tree too deep.
        pending = [(os.fspath(venv), _fields(info))]
        while pending:
            folder, listed = pending.pop()
            names = []
            with os.scandir(folder) as found:
                for entry in found:
                    entries += 1
                    _need(entries <= _MAX_ENTRIES)
                    names.append(entry.name)
            _need(_fields(os.lstat(folder)) == listed)
            for name in sorted(names):
                path = os.path.join(folder, name)
                info = os.lstat(path)
                seen = [path, _fields(info)]
                target = None
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(path)
                    info = os.stat(path)
                    seen += [target, os.path.realpath(path, strict=True), _fields(info)]
                fields = _fields(info)
                if stat.S_ISDIR(info.st_mode):
                    if target is None:
                        pending.append((path, fields))
                    else:
                        # The one directory link environments have.  The walk takes lib itself, and
                        # declines it where it is a link too.
                        _need(target == "lib" and path == os.path.join(venv, "lib64"))
                else:
                    _need(stat.S_ISREG(info.st_mode))
                    if fields not in digests:
                        left -= info.st_size
                        _need(left >= 0)
                        digests[fields] = _digest(path, fields, info.st_size)
                    seen.append(digests[fields])
                whole.update(repr(seen).encode())
        return whole.hexdigest()
    except OSError:     # anything else, such as a stop, goes on up
        return None
