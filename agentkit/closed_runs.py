"""A receipt is safe to leave out of a diagnostic's read when its run started before the read's
cutoff and its ending is settled for good: a state in `record.ENDED`, no `gate_turn`, and stopped,
reported or handed back (`handback.already_handed_back`).  Each of those is in the receipt's bytes
and none turns with the clock or a recovery, so the same bytes settle the same run whenever read.

A hint under config.STATE binds each settled run's start and the two facts night review needs
to the receipt bytes with SHA-256. No time or inode is trusted, so a coarse stamp, a clock step,
a link swapped between stat and read, a digit changed in the hint or a writer racing this read
costs a parse, never a run.
"""

from collections import namedtuple
from contextlib import suppress
import hashlib
import io
import json
import math

from . import config, handback, history, orch, record

HINT = "closed-runs.json"
_VERSION = 2    # bump when `_settled` or `ReceiptFacts` changes so older hints re-parse
ReceiptFacts = namedtuple("ReceiptFacts", "sandbox merged")


def _number(value):
    """Whether `value` is a finite number, a bool being none."""
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _digest(start, data, sandbox, merged):
    # a number's repr holds no newline, so each field ends cleanly
    digest = hashlib.sha256(b"v%d\n%r\n%d%d\n" % (_VERSION, start, sandbox, merged))
    digest.update(data)
    return digest.hexdigest()


def _settled(state):
    return (state.get("state") in record.ENDED and "gate_turn" not in state
            and (state.get("state") == "stopped" or bool(state.get("reported"))
                 or handback.already_handed_back(state)))


def _load_hint(path, names):
    # Cap reads to current run names and drop invalid entries before scanning receipts.
    limit = max(1 << 20, sum(len(name) * 6 + 160 for name in names))
    with suppress(OSError, ValueError, RecursionError, MemoryError):
        raw = config.read_regular(path, limit + 1)
        if len(raw) <= limit:
            loaded = json.loads(raw)
            held = hashlib.sha256(json.dumps(loaded, sort_keys=True).encode()).digest()
            return ({k: v for k, v in loaded.items() if k in names and isinstance(v, list)
                     and len(v) == 4 and _number(v[0]) and type(v[1]) is str and len(v[1]) == 64
                     and type(v[2]) is bool and type(v[3]) is bool}
                    if isinstance(loaded, dict) else {}), held
    return {}, None


def pending(since, receipts=None):
    """Return (runs, remember). Runs are readable (directory, record) pairs in
    `record.run_dirs` order, except settled runs started before `since`. Fill `receipts`
    with every readable run's facts by directory name, including those left out.
    Call remember() after the diagnostic succeeds to replace the hint if its entries changed."""
    if receipts is not None:
        receipts.clear()
    dirs = record.run_dirs()
    hint, held = _load_hint(path := config.STATE / HINT, {d.name for d in dirs})
    found, settled = [], {}
    for directory in dirs:
        try:
            data = config.read_regular(directory / "run.json")
        except OSError:
            continue
        entry = hint.get(directory.name)
        if entry and entry[0] < since and entry[1] == _digest(entry[0], data, *entry[2:]):
            facts = ReceiptFacts(*entry[2:])
        else:
            try:
                # Decode the same bytes we digested, as `record._state` would read them.
                state = record._parsed(io.TextIOWrapper(io.BytesIO(data)).read())
            except (ValueError, RecursionError):
                continue
            if state is None:
                continue
            facts = ReceiptFacts(history.sandbox(state.get("repo")), bool(state.get("merged")))
            start = state.get("started_at")
            entry = None
            if _number(start) and _settled(state):
                entry = [start, _digest(start, data, *facts), *facts]
            if entry is None or not start < since:
                found.append((directory, state))
        if receipts is not None:
            receipts[directory.name] = facts
        if entry is not None:
            settled[directory.name] = entry

    def remember():
        # Compare as JSON written alike: a start of 1000.0 equals 1000, yet digests otherwise.
        with suppress(OSError):
            if settled or held is not None or path.exists() or path.is_symlink():
                kept = json.dumps(settled, sort_keys=True).encode()
                if hashlib.sha256(kept).digest() != held:
                    orch.replace_file(path, kept)

    return found, remember
