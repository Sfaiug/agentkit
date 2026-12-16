"""A file parsed again only once stat says it changed: its device, inode, mtime, ctime or size.

ak writes its state files whole, so a file whose stat reads as it did when it was parsed still
holds what was parsed from it, and a screen open all day reads only the files that moved.  A file
changed within the second before it is read is read again next time: a filesystem's clock can
give two writes in one tick the same times.  A directory is a file too, its listing its parse.
What comes back is every caller's: read it, never change it in place.
"""

import os
import threading
import time

FRESH = 1_000_000_000      # ns since its last change in which a file vouches for no parse
_KEPT = {}                 # (path, parse): (its stat, what parse made of it, confirmed by a read)
_LOCK = threading.Lock()


def read(path, parse, *, from_text=None):
    """`parse(path)` while the file's stat is unchanged. With its equivalent `from_text(text)`,
    take the stamp from the file opened, even if the path changed between stat and open."""
    key = os.fspath(path), parse
    with _LOCK:
        before = _KEPT.get(key)
    try:
        info = os.stat(path)
    except OSError:
        if before is not None:
            with _LOCK:
                if _KEPT.get(key) is before:
                    _KEPT.pop(key, None)
        raise
    stamp = _stamp(info)
    with _LOCK:
        found = _KEPT.get(key)
        if found is not None and found[0] == stamp:
            if not found[2]:
                # Replace the entry on confirmation so a delayed read holding the hint sees it moved.
                _KEPT[key] = stamp, found[1], True
            return found[1]
    # ctime, which no `touch` sets back, on time_ns, which tests faking time.time leave real
    if from_text is None:
        mature = time.time_ns() - info.st_ctime_ns >= FRESH
        value = parse(path)
    else:
        # Stamp and age-check the opened descriptor across the read so a same-tick or in-place
        # rewrite cannot pair old or torn bytes with a matching stamp.
        with path.open() as source:
            try:
                info = os.fstat(source.fileno())
            except OSError:
                info = None
            else:
                mature = time.time_ns() - info.st_ctime_ns >= FRESH
            text = source.read()
            if info is not None:
                try:
                    after = os.fstat(source.fileno())
                except OSError:
                    info = None
        value = from_text(text)
        if info is None:
            return value
        stamp = _stamp(info)
        if _stamp(after) != stamp:
            return value
    with _LOCK:
        found = _KEPT.get(key)
        if found is not None and found[2]:
            if found[0] == stamp:
                return found[1]
            if found is not before:
                return value
        if mature:
            _KEPT[key] = stamp, value, True
    return value


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def current(path, parse):
    """What `read` keeps of `parse(path)` while the file's stat still reads as it was, else None:
    a reader wanting less of a file than `parse` makes takes it from there, keeping nothing more."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
    try:
        return found[1] if found is not None and found[0] == _stamp(os.stat(path)) else None
    except OSError:
        return None


def kept(path, parse):
    """The stat `read` keeps `parse(path)` under and what it made of the file, None for none."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
    return found[:2] if found is not None else None


def written(path, parse, value):
    """When the file `read` keeps `value` from was last written, in ns; None when it keeps no such
    value: the file changed too freshly for it to."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
    return found[0][2] if found is not None and found[1] is value else None


def forget(path, parse):
    """Drop what `parse` made of a file gone, which `read` forgets only once asked for it."""
    key = os.fspath(path), parse
    with _LOCK:
        _KEPT.pop(key, None)


def keep(path, parse, stamp, value):
    """What another process's `kept` said of `parse(path)`, unless this one keeps its own: a
    file whose stat no longer reads `stamp` is parsed again."""
    key, entry = (os.fspath(path), parse), (tuple(stamp), value, False)
    with _LOCK:
        _KEPT.setdefault(key, entry)
