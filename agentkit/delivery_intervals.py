"""Read-only post-review delivery intervals for covered runs on one landing line.

Population: each distinct run in the last `batch_size` entries of `members` for a
completed full check (`decision='check'`, `outcome IN ('pass', 'over')`) on the
exact landing `line` ending within `[since, now]`, taking the latest such check
per run. Nothing is inferred from repo basenames, context members, or phases.

Missing evidence: absent optional columns (`reviews.approved_at`,
`reviews.reviewed_head_sha`, `runs.merge_observed_at`), legacy rows, missing
`runs` rows, unrecorded approvals, unobserved merges, and unverified `live_at`
stay `None`, never zero or inferred from `finished_at`.
"""

import json
import math
import re

_REAL_HEAD = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_DECISION_COLS = {"line", "run_id", "members", "batch_size", "decision",
                  "started_at", "finished_at", "outcome"}


def _finite(v): return type(v) in (int, float) and math.isfinite(v)
def _time(v, upper): return float(v) if _finite(v) and 0 < v <= upper else None
def _cols(db, table): return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _covered(decider, raw_members, batch_size):
    if not isinstance(raw_members, str) or type(batch_size) is not int or batch_size <= 0:
        return None
    try:
        members = json.loads(raw_members)
    except (TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(members, list) or not members or batch_size > len(members)
            or any(not isinstance(m, str) or not m or m != m.strip() for m in members)
            or len(set(members)) != len(members)):
        return None
    suffix = members[-batch_size:]
    return suffix if isinstance(decider, str) and decider in suffix else None


def _query_ids(db, template, ids):
    items = list(ids)
    for start in range(0, len(items), 500):
        batch = items[start:start + 500]
        yield from db.execute(template.format(",".join("?" * len(batch))), batch)


def samples(db, line, since, now):
    """One dict per distinct run covered by a passing full check on `line` in `[since, now]`."""
    if (not isinstance(line, str) or not line or not _finite(since) or not _finite(now)
            or now <= 0 or since > now or not _DECISION_COLS <= _cols(db, "landing_decisions")):
        return []
    candidates, seen = [], set()
    for rowid, decider, members, batch_size, started, finished in db.execute(
            "SELECT rowid, run_id, members, batch_size, started_at, finished_at "
            "FROM landing_decisions WHERE line = ? AND decision = 'check' "
            "AND outcome IN ('pass', 'over') AND typeof(started_at) IN ('integer', 'real') "
            "AND typeof(finished_at) IN ('integer', 'real') "
            "AND finished_at >= ? AND finished_at <= ?", (line, since, now)):
        check_start, check_end = _time(started, now), _time(finished, now)
        covered = _covered(decider, members, batch_size)
        if not covered or check_start is None or check_end is None or check_start > check_end or check_end < since:
            continue
        candidates.append(((check_end, check_start, rowid), covered))
        seen.update(covered)
    if not candidates:
        return []

    run_cols = _cols(db, "runs")
    runs = {}
    if "run_id" in run_cols:
        select = ", ".join(c if c in run_cols else "NULL"
                           for c in ("started_at", "merge_observed_at", "live_at"))
        for run_id, started, merged, live in _query_ids(
                db, f"SELECT run_id, {select} FROM runs WHERE run_id IN ({{}})", seen):
            runs[run_id] = (started, merged, live)

    latest = {}
    for rank, covered in candidates:
        for run_id in covered:
            run_start = _time(runs.get(run_id, (None, None, None))[0], now)
            if (run_start is None or rank[1] >= run_start) and (run_id not in latest or rank > latest[run_id]):
                latest[run_id] = rank
    if not latest:
        return []

    approvals = {}
    if {"run_id", "approved_at", "reviewed_head_sha"} <= _cols(db, "reviews"):
        for run_id, at, head in _query_ids(
                db, "SELECT run_id, approved_at, reviewed_head_sha FROM reviews "
                    "WHERE run_id IN ({}) AND approved_at IS NOT NULL AND reviewed_head_sha IS NOT NULL",
                latest):
            when = _time(at, now)
            if when is not None and isinstance(head, str) and _REAL_HEAD.fullmatch(head) and head.strip("0"):
                approvals.setdefault(run_id, []).append(when)

    result = []
    for run_id, (check_end, check_start, _rowid) in sorted(
            latest.items(), key=lambda item: (item[1][0], item[1][1], item[0])):
        raw_start, raw_merged, raw_live = runs.get(run_id, (None, None, None))
        run_start = _time(raw_start, now)
        valid = [t for t in approvals.get(run_id, ())
                 if t <= check_start and (run_start is None or t >= run_start)]
        merged = _time(raw_merged, now)
        merged = None if merged is not None and merged < check_end else merged
        live = _time(raw_live, now)
        live = None if live is not None and live < (merged if merged is not None else check_end) else live
        result.append({
            "run_id": run_id, "check_started_at": check_start, "check_finished_at": check_end,
            "first_approved_at": min(valid) if valid else None,
            "last_approved_at": max(valid) if valid else None,
            "merge_observed_at": merged, "live_at": live,
        })
    return result
