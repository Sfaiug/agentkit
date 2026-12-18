"""A file parsed again only once stat says it changed: its device, inode, mtime, ctime or size.

ak writes its state files whole, so a file whose stat reads as it did when it was parsed still
holds what was parsed from it, and a screen open all day reads only the files that moved.  A file
changed within the second before it is read is read again next time: a filesystem's clock can
give two writes in one tick the same times.  A directory is a file too, its listing its parse.
What comes back is every caller's: read it, never change it in place.
"""

from dataclasses import dataclass
import os
import threading
import time

FRESH = 1_000_000_000      # ns since its last change in which a file vouches for no parse
_KEPT = {}                 # (path, parse): _Entry
_LOCK = threading.Lock()


@dataclass(eq=False, slots=True)
class _Entry:
    stamp: tuple
    value: object
    hint: bool = False
    confirmations: int = 0


class _Kept(tuple):
    """A `(stamp, value)` snapshot from `kept`, recording the entry and hit count it observed."""

    def __new__(cls, entry):
        self = super().__new__(cls, (entry.stamp, entry.value))
        self._entry, self._confirmations = entry, entry.confirmations
        return self


def _same_snapshot(entry, snapshot):
    if isinstance(snapshot, _Kept):
        return entry is snapshot._entry and entry.confirmations == snapshot._confirmations
    return entry is not None and entry.stamp == snapshot[0] and entry.value is snapshot[1]


def _match(found, stamp, before=None, *, promote=True):
    # A forgotten snapshot can still answer the lookup, but only a live hit needs protecting.
    if found is not None and found.stamp == stamp:
        if promote:
            found.hint = False
        found.confirmations += 1
        return found
    if before is not None and before.stamp == stamp:
        return before


def _snapshot(key):
    entry = _KEPT.get(key)
    return entry, entry.confirmations if entry is not None else 0


def read(path, parse, *, from_text=None, exclude=None):
    """`parse(path)` while the file's stat is unchanged. With `from_text(text)`, stamp the
    opened file; with `exclude=(other, snapshot)`, skip parsing when `parse` has no entry and
    `other` still keeps that snapshot at the current stamp."""
    key = os.fspath(path), parse
    excl_key = (os.fspath(path), exclude[0]) if from_text is not None and exclude is not None else None
    before_excl = excl_confirmations = None
    with _LOCK:
        before, confirmations = _snapshot(key)
        before_hint = before.hint if before is not None else False
        if excl_key is not None:
            entry, count = _snapshot(excl_key)
            if _same_snapshot(entry, exclude[1]):
                before_excl, excl_confirmations = entry, count
    try:
        info = os.stat(path)
    except OSError:
        if before is not None or before_excl is not None:
            with _LOCK:
                if before is not None and (_KEPT.get(key) is before and before.hint == before_hint
                                           if from_text is None
                                           else _snapshot(key) == (before, confirmations)):
                    del _KEPT[key]
                if before_excl is not None and _snapshot(excl_key) == (before_excl, excl_confirmations):
                    del _KEPT[excl_key]
        raise
    stamp = _stamp(info)
    # ctime, which no `touch` sets back, on time_ns, which tests faking time.time leave real
    if from_text is None:
        with _LOCK:
            if match := _match(_KEPT.get(key), stamp):
                return match.value
        mature = time.time_ns() - info.st_ctime_ns >= FRESH
        value = parse(path)
        with _LOCK:
            found = _KEPT.get(key)
            if found is not None and not found.hint:
                if found.stamp == stamp:
                    found.confirmations += 1
                    return found.value
                if found is not before or before_hint:
                    return value
            if mature:
                _KEPT[key] = _Entry(stamp, value)
        return value
    else:
        with _LOCK:
            if match := _match(_KEPT.get(key), stamp, before):
                return match.value
            if (excl_key is not None and before is None and key not in _KEPT
                    and stamp == exclude[1][0]
                    and (kept := _KEPT.get(excl_key)) is not None
                    and kept.value is exclude[1][1] and _match(kept, stamp) is not None):
                return None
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
        found, hits = _snapshot(key)
        if match := _match(found, stamp, before):
            return match.value
        if not hits or (found is before and hits == confirmations):
            if mature and (found is None or found is before or found.hint):
                _KEPT[key] = _Entry(stamp, value)
            return value
    if not mature:
        return value
    # Another reader confirmed a different stamp while we read; recheck which one the path names.
    latest = _restat(path)
    with _LOCK:
        if match := _match(_KEPT.get(key), stamp):
            return match.value
        if latest == stamp and _snapshot(key) == (found, hits):
            _KEPT[key] = _Entry(stamp, value)
    return value


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _restat(path):
    try:
        return _stamp(os.stat(path))
    except OSError:
        return None


def current(path, parse):
    """What `read` keeps of `parse(path)` while the file's stat still reads as it was, else None:
    a reader wanting less of a file than `parse` makes takes it from there, keeping nothing more."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
    if found is None or (stamp := _restat(path)) is None:
        return None
    with _LOCK:
        match = _match(_KEPT.get(key), stamp, found, promote=False)
    return match.value if match is not None else None


def kept(path, parse):
    """The stat `read` keeps `parse(path)` under and what it made of the file, None for none."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
        return _Kept(found) if found is not None else None


def written(path, parse, value):
    """When the file `read` keeps `value` from was last written, in ns; None when it keeps no such
    value: the file changed too freshly for it to."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
    return found.stamp[2] if found is not None and found.value is value else None


def forget(path, parse):
    """Drop what `parse` made of a file gone, which `read` forgets only once asked for it."""
    key = os.fspath(path), parse
    with _LOCK:
        _KEPT.pop(key, None)


def keep(path, parse, stamp, value):
    """What another process's `kept` said of `parse(path)`, unless this one keeps its own: a
    file whose stat no longer reads `stamp` is parsed again."""
    key, entry = (os.fspath(path), parse), _Entry(tuple(stamp), value, hint=True)
    with _LOCK:
        _KEPT.setdefault(key, entry)


def move(path, source, value, target, compact, *, before=None):
    """Move a freshly parsed `source` entry holding `value` to `compact` under `target` at the
    same stamp, leaving hints, confirmed hits and newer `target` entries intact."""
    source_key, target_key = (os.fspath(path), source), (os.fspath(path), target)
    with _LOCK:
        found = _KEPT.get(source_key)
        if found is None or found.value is not value or found.hint or found.confirmations:
            return False
        del _KEPT[source_key]
        existing = _KEPT.get(target_key)
        if existing is None or (before is not None and _same_snapshot(existing, before)):
            _KEPT[target_key] = _Entry(found.stamp, compact)
        return True
