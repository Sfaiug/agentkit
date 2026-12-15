"""Runner-reported flakes in chosen checks of a reviewed head that reached merge."""

import math
from pathlib import Path
import re
import sqlite3

from . import config, record

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")

# A second command on the same attempt leaves the reporter ambiguous.
_CANDIDATES = """
SELECT DISTINCT CAST(t.test AS BLOB), CAST(t.run_id AS BLOB), CAST(r.change AS BLOB),
                CAST(t.tree AS BLOB), CAST(r.merge_sha AS BLOB), t.at
FROM test_reds t
JOIN checks c USING (run_id, tree, round, kind)
JOIN runs r USING (run_id)
LEFT JOIN test_reds red ON red.run_id=t.run_id AND red.tree=t.tree AND red.round=t.round
    AND red.kind=t.kind AND red.test=t.test AND red.flaky=0
WHERE r.repo=?1 AND r.final_state='pass'
    AND t.kind='chosen' AND t.flaky=1 AND t.at BETWEEN ?2 AND ?3
    AND typeof(t.round)='integer' AND t.round>0 AND red.run_id IS NULL
    AND c.command=?4 AND c.exit=0 AND c.narrow=0 AND c.rerun=0
    AND (SELECT count(*) FROM checks other WHERE other.run_id=t.run_id
         AND other.kind=t.kind AND other.tree=t.tree AND other.round=t.round)=1
    -- Bound the entire chain above negative infinity and below the finite cutoff.
    AND c.started_at > -9e999 AND c.started_at<=c.finished_at AND c.finished_at<=t.at
    AND r.finished_at BETWEEN t.at AND ?3
    AND typeof(t.test)='text' AND typeof(t.run_id)='text' AND typeof(r.change)='text'
    AND typeof(t.tree)='text' AND typeof(r.merge_sha)='text'
"""


def _name(value):
    return (isinstance(value, str) and bool(value.strip())
            and "\0" not in value and value.splitlines() == [value])


def _receipt(run_id, checkout, target):
    """The approved head and merge of this checkout's run, if still recorded."""
    if (not _name(run_id) or run_id in (".", "..") or run_id != run_id.strip()
            or re.search(r"[/\\\x00-\x1f\x7f]", run_id)):
        return
    try:
        state = record.saved(config.RUNS / run_id)
        if not state or record.no_review(state):
            return
    except (AttributeError, TypeError, ValueError, OverflowError):
        return   # malformed saved policy
    branch = state.get("target") or state.get("base")
    if (state.get("run_id") != run_id or state.get("repo") != str(checkout)
            or not isinstance(branch, str) or branch.removeprefix("origin/") != target):
        return
    if (state.get("state") != "pass" or state.get("merged") is not True
            or any(state.get(k) for k in ("on_target", "repair", "unattended", "followup"))):
        return
    notes = state.get("followups", [])
    if not isinstance(notes, list) or any(not isinstance(n, str) or n.startswith("flaky:") for n in notes):
        return
    review = state.get("review")
    if isinstance(review, dict) and not review.get("no_review"):
        return review.get("passed_head_sha"), record.merge_sha(state)


def sightings(db, checkout, target, command, since, until):
    """Distinct (test, run_id, change, reviewed_head, merge_sha, at) observations in [since, until]."""
    if (not isinstance(checkout, Path) or not checkout.is_absolute() or not checkout.name
            or not _name(target)
            or not isinstance(command, str) or not command.strip() or "\0" in command
            or not all(type(t) in (float, int) for t in (since, until))
            or not -math.inf < since <= until < math.inf):
        return []
    found, receipts = [], {}
    try:
        # Decode per row so one damaged TEXT value cannot hide the rest.
        encoding = db.execute("PRAGMA encoding").fetchone()[0]
        for *raw, at in db.execute(_CANDIDATES, (checkout.name, since, until, command)):
            try:
                test, run_id, change, head, merge = (v.decode(encoding) for v in raw)
            except UnicodeDecodeError:
                continue
            if (not _name(test) or not _name(change)
                    or not all(_SHA.fullmatch(sha) and sha.strip("0") for sha in (head, merge))):
                continue
            if run_id not in receipts:
                receipts[run_id] = _receipt(run_id, checkout, target)
            if receipts[run_id] == (head, merge):
                found.append((test, run_id, change, head, merge, at))
    except (sqlite3.Error, UnicodeError, OverflowError):
        return []
    return found
