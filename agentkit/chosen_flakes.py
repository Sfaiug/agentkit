"""Runner-reported flakes in chosen checks of a reviewed head that reached merge."""

from itertools import groupby
import math
from pathlib import Path
import re
import sqlite3

from . import config, history, look, record, transitions

_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")

# Keep even unusable checks in the join. Dropping one could hide a second attempt.
_CANDIDATES = """
SELECT CAST(t.test AS BLOB), CAST(t.run_id AS BLOB), CAST(r.change AS BLOB),
       CAST(t.tree AS BLOB), CAST(r.merge_sha AS BLOB), t.at, t.rowid,
       CAST(c.split_id AS BLOB),
       CASE WHEN c.command=?4 AND c.exit=0 AND c.narrow=0 AND c.rerun IN (0,1)
                 AND typeof(c.split_id) IN ('null','text') THEN c.rerun END,
       CASE WHEN c.started_at BETWEEN r.started_at AND r.finished_at THEN c.started_at END,
       CASE WHEN c.finished_at BETWEEN c.started_at AND r.finished_at THEN c.finished_at END
FROM test_reds t
JOIN checks c USING (run_id, tree, round, kind)
JOIN runs r USING (run_id)
LEFT JOIN test_reds red ON red.run_id=t.run_id AND red.tree=t.tree AND red.round=t.round
    AND red.kind=t.kind AND red.test=t.test AND red.flaky=0
WHERE r.repo=?1 AND r.final_state='pass'
    AND t.kind='chosen' AND t.flaky=1 AND t.at BETWEEN ?2 AND ?3
    AND typeof(t.round)='integer' AND t.round>0 AND red.run_id IS NULL
    AND r.started_at > -9e999 AND r.finished_at BETWEEN t.at AND ?3
    AND typeof(t.test)='text' AND typeof(t.run_id)='text' AND typeof(r.change)='text'
    AND typeof(t.tree)='text' AND typeof(r.merge_sha)='text'
ORDER BY t.rowid, c.rowid
"""


def _name(value):
    return (isinstance(value, str) and bool(value.strip())
            and "\0" not in value and value.splitlines() == [value])


def _interval(start, end):
    return (type(start) in (float, int) and type(end) in (float, int)
            and -math.inf < start <= end < math.inf)


def _receipt(run_id, checkout, target, change):
    """The approved head, merge and dates of this checkout's run, if still recorded."""
    if (not _name(run_id) or run_id in (".", "..") or run_id != run_id.strip()
            or re.search(r"[/\\\x00-\x1f\x7f]", run_id)):
        return
    try:
        with look.aside():   # A different process may have replaced the receipt during this pass.
            state = record.saved(config.RUNS / run_id)
        if not state or record.no_review(state):
            return
    except (AttributeError, TypeError, ValueError, OverflowError):
        return   # malformed saved policy
    branch = state.get("target", state.get("base"))
    if (state.get("run_id") != run_id or state.get("repo") != str(checkout)
            or not isinstance(branch, str) or branch.removeprefix("origin/") != target):
        return
    if (state.get("state") != "pass" or state.get("merged") is not True or state.get("verdict") != "PASS"
            or state.get("on_target") or state.get("unattended")
            or transitions.run_kind(state) not in ("task", "seat PR")):
        return
    pr = state.get("review_pr")
    if pr is not None and (state.get("own_pr") is not True or not transitions.pr_key(pr)
                           or transitions.change_name(state) != change):
        return
    notes = state.get("followups", [])
    if not isinstance(notes, list) or any(not isinstance(n, str) or n.startswith("flaky:") for n in notes):
        return
    review = state.get("review")
    if not isinstance(review, dict) or review.get("no_review") or review.get("verdict") != "PASS":
        return
    code = review.get("returncode")
    if (pr or "returncode" in review) and (type(code) is not int or code != 0):
        return
    start, end = state.get("started_at"), state.get("finished_at")
    if _interval(start, end) and (review.get("done_when") is True
                                  or pr and review.get("done_when", False) is None):
        return review.get("passed_head_sha"), record.merge_sha(state), start, end


def _attempt(rows, encoding, at):
    """Bounds covering the report and its complete green attempt."""
    splits = []
    first, last = at, at
    finished_by_report = False
    for *_, split, rerun, started, finished in rows:
        # history._started sees the same command again after the first insert, in any group order.
        if rerun != bool(splits) or started is None or finished is None:
            return
        splits.append(split.decode(encoding) if split is not None else None)
        first, last = min(first, started), max(last, finished)
        finished_by_report |= finished <= at
    if finished_by_report and history.complete_chosen_groups(splits):
        return first, last


def sightings(db, checkout, target, command, since, until):
    """Distinct (test, run_id, change, reviewed_head, merge_sha, at) observations in [since, until]."""
    if (not isinstance(checkout, Path) or not checkout.is_absolute() or not checkout.name
            or not _name(target) or not _interval(since, until)
            or not isinstance(command, str) or not command.strip() or "\0" in command):
        return []
    found, receipts = {}, {}
    try:
        # Decode per row so one damaged TEXT value cannot hide the rest.
        encoding = db.execute("PRAGMA encoding").fetchone()[0]
        if isinstance(encoding, bytes):
            encoding = encoding.decode("ascii")
        rows = db.execute(_CANDIDATES, (checkout.name, since, until, command))
        for (*raw, at, _), checks in groupby(rows, lambda row: row[:7]):
            try:
                attempt = _attempt(checks, encoding, at)
                if not attempt:
                    continue
                test, run_id, change, head, merge = (v.decode(encoding) for v in raw)
            except UnicodeDecodeError:
                continue
            if (not _name(test) or not _name(change)
                    or not all(_SHA.fullmatch(sha) and sha.strip("0") for sha in (head, merge))):
                continue
            if run_id not in receipts:
                receipts[run_id] = _receipt(run_id, checkout, target, change)
            if not receipts[run_id]:
                continue
            approved, merged, start, end = receipts[run_id]
            first, last = attempt
            if (approved, merged) == (head, merge) and start <= first and last <= end <= until:
                found[test, run_id, change, head, merge, at] = None
    except (sqlite3.Error, UnicodeError, OverflowError):
        return []
    return list(found)
