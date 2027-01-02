"""A file parsed again only once stat says it changed: its device, inode, mtime, ctime or size.

ak writes its state files whole, so a file whose stat reads as it did when it was parsed still
holds what was parsed from it, and a screen open all day reads only the files that moved.  A file
changed within the second before it is read is read again next time: a filesystem's clock can
give two writes in one tick the same times.  A directory is a file too, its listing its parse.
What comes back is every caller's: read it, never change it in place.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import gc
from itertools import compress
import os
from pathlib import Path
import threading
import time
import weakref


class _CensusLock:
    """Held by `menu.run_records` across its read and save so sibling threads cannot erase
    kept entries before the census records them, while the menu's own scan still updates them."""

    def __init__(self):
        self._lock = threading.Lock()
        self._owner = None

    def acquire(self, *args, **kwargs):
        if not self._lock.acquire(*args, **kwargs):
            return False
        self._owner = threading.get_ident()
        return True

    def release(self):
        self._owner = None
        self._lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()

    def locked(self):
        return self._lock.locked()

    def held_by_other(self):
        owner = self._owner
        return owner is not None and owner != threading.get_ident()


FRESH = 1_000_000_000      # ns since its last change in which a file vouches for no parse
_KEPT = {}                 # (path, parse): _Entry
_LISTINGS = set()          # one _Watch per read in progress
_ABSENT = FileNotFoundError, NotADirectoryError, IsADirectoryError  # a file gone, unlike any stamp
_LOCK = threading.Lock()
CENSUS_LOCK = _CensusLock()


@dataclass(eq=False, slots=True)
class _Entry:
    stamp: tuple
    value: object
    hint: bool = False
    confirmations: int = 0


def _match(found, stamp, before=None, *, promote=True):
    # A forgotten snapshot can still answer the lookup, but only a live hit needs protecting.
    if found is not None and found.stamp == stamp:
        if promote:
            found.hint = False
        found.confirmations += 1
        return found
    if before is not None and before.stamp == stamp:
        return before


def _whole(key, stamp, before=None):
    if key is not None:
        return _match(_KEPT.get(key), stamp, before, promote=False)


def _snapshot(key):
    entry = _KEPT.get(key)
    return entry, entry.confirmations if entry is not None else 0


def _retire(key):
    del _KEPT[key]
    _changed((key, _retire), None)  # heard by plain text readers alone: their parse may predate it


class _Reading:
    """Lives only on the iterator stack, even when a debugger keeps every Python frame."""


class _Watch(weakref.ref):
    """Collect changes to the keys of a live read."""
    __slots__ = "keys", "changes"
    __hash__ = object.__hash__   # discard can first hash a dead watch if cancelled before add


def _changed(key, stamp):
    # Readers can leave without the lock, even during a collection inside a C call.
    for watch in list(_LISTINGS):
        if key in watch.keys:
            # Dereferencing the watch would keep a cancelled read alive. Check membership
            # inside set.update so no Python step can separate the check from delivery.
            live = map(_LISTINGS.__contains__, (watch,))
            watch.changes.update(compress((stamp,), live))


def _store(key, entry):
    _KEPT[key] = entry
    _changed(key, entry.stamp)


def _protected(entry):
    # A non-None kept entry stays put against sibling threads while a menu census is saving.
    return entry is not None and entry.value is not None and CENSUS_LOCK.held_by_other()


def measure(fileno, read, observe=None):
    """Only an opened file unchanged across the read can vouch for the result."""
    try:
        info = os.fstat(fileno())
    except OSError:
        return read(), None, False
    mature = time.time_ns() - info.st_ctime_ns >= FRESH
    observe and observe(_stamp(info))
    value = read()
    stamp = _stamp(info)
    try:
        after = _stamp(os.fstat(fileno()))
    except OSError:
        after = None
    observe and after is not None and observe(after)
    return value, stamp if stamp == after else None, mature


class _Refresh(tuple):
    """A whole's key with what one compact lookup saw of its file, to retire it once obsolete."""
    last = checked = answered = None

    def snapshot(self, compact):
        whole, _ = self.before = _snapshot(self)
        self.known = {compact and compact.stamp, whole and whole.stamp}
        return self.before

    def lookup(self, operation, *args):
        try:
            return operation(*args)
        except _ABSENT:
            self.last = _ABSENT
            raise

    def observe(self, stamp):
        self.last = stamp
        self.known.add(stamp)

    def match(self, stamp, before=None):
        self.answered = _whole(self, stamp, before)
        return self.answered

    def recheck(self, path, now):
        latest = _restat(path, missing=_ABSENT)
        # A failed look after one that saw the whole change leaves nothing to judge it by.
        self.last = latest or (None if self.checked else self.last)
        self.checked = now if latest else False
        return latest

    def retire(self, path):
        retried = False
        # Unlocked first, so a warm lookup finding no whole or the current one takes no lock.
        while self.last not in (None, getattr(_KEPT.get(self), "stamp", self.last)):
            with _LOCK:
                now = entry, hits = _snapshot(self)
                if entry is None or entry.stamp == self.last or _protected(entry):
                    return
                confirmed = hits or not entry.hint
                if confirmed and self.answered:
                    return  # A snapshot answer cannot displace another reader's confirmed whole.
                # A stat vouches only against a whole kept since the snapshot before it. After a
                # failed one, only an unconfirmed stamp the lookup saw replaced goes.
                if now == (self.checked or self.before) or (
                        self.checked is False and not confirmed and entry.stamp in self.known):
                    return _retire(self)
                if self.checked is False or self.checked and (confirmed or retried):
                    return
            # Give a hint replaced during a recheck (including _publish's) just one more look.
            retried = self.checked is not None
            self.recheck(path, now)


@contextmanager
def unswept():
    """Read much that stays without Python's collector, which would stop every thread again and
    again to search it for garbage, and plain data holds none.  Frozen and let go at once, it is
    in the generation searched least, with no search on its way there.  Never left frozen: a freeze
    takes all the process holds, and a cycle another thread is in would then stay for good."""
    gc.disable()
    try:
        yield
    finally:
        gc.freeze()
        gc.unfreeze()
        gc.enable()


def read(path, parse, *, from_text=None, select=None, from_open=None, prefer=None):
    """Reuse `parse(path)` while its stat is unchanged. With `from_text`, stamp the opened file.
    `from_open(path)` can instead return `measure`'s result for its own descriptor.
    With `select=(compact, want)`, keep just `compact(value)` for a rejected parse. A compact
    hit can rule out a record without opening it when there is no whole entry.
    A compact text reader can `prefer` a matching whole parse without promoting a hint."""
    key = os.fspath(path), parse
    preferred = _Refresh((key[0], prefer)) if prefer is not None and from_text is not None else None
    if from_open is None and from_text is None:
        return _read(path, key, from_text, select)
    # Only map's iterator holds the _Reading. Unwinding drops it and calls discard
    # without entering a cleanup lock or running interruptible Python code.
    for watch in map(_Watch, [_Reading()], [_LISTINGS.discard]):
        # Either entry can appear and disappear again while stat is in progress.
        watch.keys = (key, preferred) if preferred else (key,) if from_open else ((key, _retire),)
        watch.changes = set()
        try:
            return _read(path, key, from_text, select, from_open, preferred, watch)
        finally:
            preferred and preferred.retire(path)


def _read(path, key, from_text, select, from_open=None, preferred=None, watch=None):
    changes = watch.changes if watch is not None else ()
    path_only = from_text is None and from_open is None
    _, parse = key
    compact_key = (key[0], select[0]) if select is not None else None
    with _LOCK:
        before, confirmations = _snapshot(key)
        before_hint = before.hint if before is not None else False
        shown = _snapshot(compact_key) if select is not None else (None, 0)
        whole, hits = preferred.snapshot(before) if preferred is not None else (None, 0)
        if watch is not None:
            _LISTINGS.add(watch)
    compact = shown[0]
    ruled_out = compact is not None and (compact.value is None or not select[1](compact.value))
    try:
        # Keep the second chance a compact read had after a failed whole lookup.
        try:
            info = preferred.lookup(os.stat, path) if preferred is not None else os.stat(path)
        except OSError:
            if whole is None:
                raise
            info = preferred.lookup(os.stat, path)
    except OSError:
        if before is not None or ruled_out or preferred is not None:
            with _LOCK:
                if preferred is not None:
                    _LISTINGS.discard(watch)
                if (before is not None
                        and not _protected(before)
                        and (_KEPT.get(key) is before and before.hint == before_hint
                             if path_only
                             else _snapshot(key) == (before, confirmations))):
                    del _KEPT[key]
                if ruled_out and _snapshot(compact_key) == shown:
                    del _KEPT[compact_key]
        raise
    stamp = _stamp(info)
    preferred and preferred.observe(stamp)
    # ctime, which no `touch` sets back, on time_ns, which tests faking time.time leave real
    if path_only:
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
            if mature and not (value is None and _protected(found)):
                _store(key, _Entry(stamp, value))
        return value
    competing = False
    with _LOCK:
        if preferred is not None:
            _LISTINGS.discard(watch)
            # A matching whole from before stat is a valid snapshot. A late whole
            # may come from an older descriptor, so check for competing changes first.
            if whole is None or whole.stamp != stamp:
                competing = (any(s is not None and s != stamp for s in changes)
                             or (whole is not None and whole.confirmations != hits))
            changes.clear()
            if not competing and (match := preferred.match(stamp, whole)):
                return match.value
        elif changes and from_open is not None:
            # Only the current listing can answer now. A new scan starts after these changes.
            before, confirmations = _snapshot(key)
            changes.clear()
        hit = None if competing else _match(_KEPT.get(key), stamp, before)
        if (ruled_out and before is None and key not in _KEPT
                and _KEPT.get(compact_key) is compact and _match(compact, stamp)):
            return None
    if hit is None:
        if from_open is not None:
            value, stamp, mature = from_open(path)
        else:
            opened = (path if isinstance(path, Path) else Path(path)).open
            with (preferred.lookup(opened) if preferred else opened()) as source:
                text, stamp, mature = measure(source.fileno, source.read,
                                              preferred and preferred.observe)
            if preferred is not None and stamp is not None:
                with _LOCK:
                    if match := preferred.match(stamp, whole):
                        return match.value
            value = from_text(text)
        if select is not None and stamp is not None:
            with _LOCK:
                hit = _match(_KEPT.get(key), stamp, None if changes else before)
    if hit is not None:
        value = hit.value
    # Decide before publishing so two exclusions cannot confirm one another's temporary whole.
    refused = select is not None and (value is None or not select[1](value))
    if hit is not None or stamp is None:
        return None if refused else value
    seen = {key: (before, confirmations)}
    if select is not None:
        seen[compact_key] = shown
    if preferred is not None:
        seen[preferred] = whole, hits
    if refused:
        _publish(path, key, seen, stamp, mature,
                 None if value is None else select[0](value), compact_key, changes)
        return None
    answer = _publish(path, key, seen, stamp, mature, value, key, changes, preferred)
    if select is not None and answer is not value and answer is not None and not select[1](answer):
        return None
    return answer


def _publish(path, key, seen, stamp, mature, value, into, changes, preferred=None):
    """A selection guards both entries, even when keeping the whole."""
    before = seen[key][0]

    def store():
        # A link repair need not change the directory stamp. A forget or a newer listing
        # of this directory still counts after another directory has taken its place.
        if None in changes or stamp in changes:
            return
        if into != key:
            # Only a successful compact publication can retire an untouched, outdated whole.
            if before is not None and not _protected(before) and _snapshot(key) == seen[key]:
                _retire(key)
            if _match(_KEPT.get(into), stamp):
                return
        elif value is None and _protected(_KEPT.get(key)):
            return
        _store(into, _Entry(stamp, value))

    with _LOCK:
        if match := preferred and preferred.match(stamp):
            return match.value
        # A compact hit still needs the checks below if there is an old whole to retire.
        fallback = None if changes else before
        if (into == key or before is None) and (match := _match(_KEPT.get(into), stamp, fallback)):
            return match.value
        if not mature:
            return value
        now = {each: _snapshot(each) for each in seen}
        found, hits = now[key]
        if into == key and not hits and found is not None and found is not before and not found.hint:
            return value
        if now == seen or (len(seen) == 1 and not hits):
            store()
            return value
    # Another reader kept or confirmed a different file. Recheck the path and both entries.
    latest = preferred.recheck(path, now[preferred]) if preferred else _restat(path)
    with _LOCK:
        if match := preferred and preferred.match(stamp):
            return match.value
        if into == key and (match := _match(_KEPT.get(key), stamp)):
            return match.value
        if latest == stamp and {each: _snapshot(each) for each in seen} == now:
            store()
    return value


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size


def _restat(path, *, missing=None):
    try:
        return _stamp(os.stat(path))
    except _ABSENT:
        return missing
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
        match = _whole(key, stamp, found)
    return match.value if match is not None else None


def kept(path, parse):
    """The stat `read` keeps `parse(path)` under and what it made of the file, None for none."""
    key = os.fspath(path), parse
    with _LOCK:
        found = _KEPT.get(key)
        return (found.stamp, found.value) if found is not None else None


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
        _changed(key, None)


def keep(path, parse, stamp, value):
    """What another process's `kept` said of `parse(path)`, unless this one keeps its own: a
    file whose stat no longer reads `stamp` is parsed again."""
    key, entry = (os.fspath(path), parse), _Entry(tuple(stamp), value, hint=True)
    with _LOCK:
        if key not in _KEPT:
            _store(key, entry)


def confirmed(parse):
    """Snapshot of `kept` by path for files this process parsed or matched."""
    with _LOCK:
        return {path: (entry.stamp, entry.value)
                for (path, reader), entry in _KEPT.items()
                if reader is parse and not entry.hint}
