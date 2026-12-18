"""Default-branch verification scheduling from one complete in-memory snapshot.

`next_check(events, now, max_lag)` replays one lineage's materialized plain `list` of
`("arrive" | "start" | "pass" | "fail" | "miss", commit, timestamp)` tuples once, with no I/O,
clock, Git, or exception catching, returning `(full_check_to_start, oldest_outstanding_time,
must_hold_fast_path)`.

One full check runs at once and each start targets the newest outstanding tip.  Passing the
active commit clears backlog only through that commit and never certifies earlier commits;
failing it keeps all debt and frees the active slot.  Failure or a miss on any seen commit
latches a hold through later passes until a reviewed reset outside this window, and oldest
outstanding age >= `max_lag` also holds.  Any invalid input or evidence fails closed as
`(None, None, True)` without inspecting or invoking rejected objects.
"""

from fractions import Fraction
import math

_HEX = frozenset("0123456789abcdef")
_INVALID = (None, None, True)


def _positive(value):
    return (type(value) is int or (type(value) is float and math.isfinite(value))) and value > 0


def _commit_id(value, width):
    if type(value) is not str:
        return 0
    size = len(value)
    if (size not in (40, 64) if width is None else size != width):
        return 0
    return size if value.strip("0") and _HEX.issuperset(value) else 0


def next_check(events, now, max_lag):
    """Next full check to start, oldest outstanding arrival time, and whether to hold."""
    if type(events) is not list or not _positive(now) or not _positive(max_lag):
        return _INVALID
    queue, seen, width, prev_ts, head, active, held = [], {}, None, None, 0, None, False
    for event in events:
        if type(event) is not tuple or len(event) != 3:
            return _INVALID
        kind, commit, ts = event
        if (type(kind) is not str or not _positive(ts) or ts > now
                or (prev_ts is not None and ts < prev_ts)):
            return _INVALID
        size = _commit_id(commit, width)
        if not size:
            return _INVALID
        width, prev_ts = size, ts
        if kind == "arrive":
            if commit in seen:
                return _INVALID
            seen[commit] = len(queue)
            queue.append((commit, ts))
        elif kind == "start":
            if active is not None or head == len(queue) or queue[-1][0] != commit:
                return _INVALID
            active = commit
        elif kind == "pass":
            if active != commit:
                return _INVALID
            head, active = seen[commit] + 1, None
        elif kind == "fail":
            if active != commit:
                return _INVALID
            active, held = None, True
        elif kind == "miss":
            if commit not in seen:
                return _INVALID
            held = True
        else:
            return _INVALID
    if head == len(queue):
        return (None, None, held)
    oldest = queue[head][1]
    to_start = queue[-1][0] if active is None else None
    must_hold = held or (Fraction(now) - Fraction(oldest) >= Fraction(max_lag))
    return (to_start, oldest, must_hold)
