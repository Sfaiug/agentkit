"""A receipt is safe to leave out of a diagnostic's read when its run started before the read's
cutoff and its ending is settled for good: a state in `record.ENDED`, no `gate_turn`, and stopped,
reported or handed back (`handback.already_handed_back`).  Each of those is in the receipt's bytes
and none turns with the clock or a recovery, so the same bytes settle the same run whenever read.

A hint under config.STATE keeps each settled run's start beside a SHA-256 of that start and the
bytes read: a run is left out unparsed only while the bytes read at its path now give that digest
again.  No time or inode is trusted, so a coarse stamp, a clock step, a link swapped between stat
and read, a digit changed in the hint or a writer racing this read costs a parse, never a run.
"""

from contextlib import suppress
import hashlib
import io
import json
import math

from . import config, handback, orch, record

HINT = "closed-runs.json"
HINT_MAX = 16 << 20     # ~100k settled entries; a corrupt or sparse file past this falls back


def _number(value):
    """Whether `value` is a finite number, a bool being none."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _digest(start, data):
    # a number's repr holds no newline, so the first one ends it
    return hashlib.sha256(b"%r\n%s" % (start, data)).hexdigest()


def _settled(state):
    return (state.get("state") in record.ENDED and "gate_turn" not in state
            and (state.get("state") == "stopped" or bool(state.get("reported"))
                 or handback.already_handed_back(state)))


def pending(since, *, remember=False):
    """Every run's (directory, record) as a fresh read of its run.json gives it, in
    `record.run_dirs` order, but for those settled that started before `since`; a record that
    cannot be read or parsed is skipped.  `remember` replaces the hint with what this read
    settled, when its entries differ; without it nothing is written."""
    path, held, hint = config.STATE / HINT, None, {}
    with suppress(OSError, ValueError, RecursionError, MemoryError):
        raw = config.read_regular(path, HINT_MAX + 1)
        if len(raw) <= HINT_MAX:
            loaded = json.loads(raw)
            held = json.dumps(loaded, sort_keys=True)
            hint = loaded if isinstance(loaded, dict) else {}
    found, settled = [], {}
    for directory in record.run_dirs():
        try:
            data = config.read_regular(directory / "run.json")
        except (OSError, MemoryError):
            continue
        entry = hint.get(directory.name)
        if not (isinstance(entry, list) and len(entry) == 2 and _number(entry[0])
                and entry[0] < since and entry[1] == _digest(entry[0], data)):
            try:
                # decoded as `record._state` reads a record, from the bytes digested; a policy
                # no dict fails `config.rename_policy` with a TypeError or AttributeError
                state = record._parsed(io.TextIOWrapper(io.BytesIO(data)).read())
            except (ValueError, RecursionError, TypeError, AttributeError, MemoryError):
                continue
            if state is None:
                continue
            start = state.get("started_at")
            entry = [start, _digest(start, data)] if _number(start) and _settled(state) else None
            if entry is None or not start < since:
                found.append((directory, state))
        if entry is not None:
            settled[directory.name] = entry
    # compared as JSON written alike: a start of 1000.0 equals 1000, yet digests otherwise
    if remember and (kept := json.dumps(settled, sort_keys=True)) != held:
        with suppress(OSError):
            orch.replace_file(path, kept.encode())
    return found
