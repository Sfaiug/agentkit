"""What holding a batch for company saved on one landing line, replayed from its frozen history.

`estimate` reads the line's hold and check rows of `landing_decisions` as (decision, members,
batch_size, started_at, finished_at, outcome) in ascending rowid order, ending just before the
hold being weighed, and only the last LIMIT of them.  Insertion order, never time, cuts them:
each check closes the interval since the check before it, so the holds ahead of the first check
never count.  An interval counts whole or not at all: each batch (its last batch_size members)
distinct run directory names, each a prefix of the next through the closing check, every start
and finish in order from the opening check's to the closing check's inside WINDOW, and the
closing check ending pass or fail.  Its wait runs from its earliest hold of exactly `ready`
changes to the closing check's start: what is left to wait once that many are ready, never the
time a smaller batch waited before.  The suite's time is the median passing check with a valid
batch inside WINDOW.

The result leaves out what a wait costs other lines, what a failed batch costs, and probe and
narrow checks.  It describes and never recommends.
"""

import json
import math
import statistics

# Holds and checks together, the horizon history.suite_pace looks back over.
LIMIT = 100
# How far back landing evidence still describes a project, round_tests' horizon too.  Kept here,
# as this module imports nothing of agentkit's, so replaying a history reads nothing else.
WINDOW = 14 * 86400


def _batch(members, size):
    """The distinct run directory names sharing a decision, or None."""
    try:
        names = json.loads(members)
    except (TypeError, ValueError, RecursionError):
        return None
    if not (isinstance(names, list) and type(size) is int and 0 < size <= len(names)):
        return None
    names = tuple(names[-size:])
    if all(isinstance(name, str) and name not in ("", ".", "..") and "/" not in name
           and "\0" not in name for name in names) and len(set(names)) == size:
        return names
    return None


def _in_order(*times):
    """Whether every time is a finite number no earlier than the one before: a clock that moved
    back could otherwise read as a change arriving."""
    return all(type(at) in (int, float) and math.isfinite(at) for at in times) and all(
        earlier <= later for earlier, later in zip(times, times[1:]))


def _sample(opening, holds, closing, ready, since, now):
    """(wait, changes that joined, whether the batch failed) between two checks, or None."""
    events = [*holds, closing]
    batches = [_batch(members, size) for _, members, size, *_ in events]
    # A hold before the opening check ended may have waited on its verdict, not for company.
    if closing[5] not in ("pass", "fail") or None in batches or not _in_order(
            since, *(time for row in (opening, *events) for time in row[3:5]), now) or any(
            later[:len(earlier)] != earlier for earlier, later in zip(batches, batches[1:])):
        return None
    starts = [row[3] for row, batch in zip(holds, batches) if len(batch) == ready]
    if starts:
        return closing[3] - starts[0], len(batches[-1]) - ready, closing[5] == "fail"
    return None


def estimate(rows, ready, now):
    """Change-seconds a hold of `ready` changes saved per comparable wait, with its evidence:
    each saved k * max(S - w, 0) - ready * w for a wait w that k more joined, S the median
    passing check; `joined` and `failed_batches` count waits.  None without a wait or a
    passing check to measure."""
    since = now - WINDOW
    checks, samples, opening, holds = [], [], None, []
    for row in rows[-LIMIT:]:
        decision, members, size, started, finished, outcome = row
        if decision == "hold":
            holds.append(row)
        elif decision == "check":
            if outcome == "pass" and _batch(members, size) and _in_order(
                    since, started, finished, now):
                checks.append(finished - started)
            if opening and (sample := _sample(opening, holds, row, ready, since, now)):
                samples.append(sample)
            opening, holds = row, []
    if not checks or not samples:
        return None
    typical = statistics.median(checks)
    saved = [joined * max(typical - wait, 0) - ready * wait for wait, joined, _ in samples]
    return {"sample_size": len(samples), "typical_check_seconds": typical,
            "gross_saved_seconds": statistics.fmean(saved),
            "spread_seconds": statistics.stdev(saved) if len(saved) > 1 else None,
            "median_wait_seconds": statistics.median(wait for wait, _, _ in samples),
            "joined": sum(joined > 0 for _, joined, _ in samples),
            "failed_batches": sum(failed for *_, failed in samples)}
