"""How long a change takes from its first review approval to verified live, against the owner's
targets: a median of at most a minute, and 95 percent live within five minutes.

The cohort counts each change once (`runs.change`, else a run's own id; never its folder, head,
plan or pull request) from its earliest timed approval across all its attempts and heads, even
one a later round overturned, through every repair, retry and deployment, to the first verified
live moment of a passing attempt at or after it.  A change without one by `now` is unfinished:
its age counts against every target it has passed.  Read from a history snapshot's `runs` and
`reviews` alone, it cannot know an approval recorded without its time (an older install's, which
gives no measurement at all), nor a change live that ak never verified live (a project without
a real `health:`), which stays unfinished.
"""

import re
import sqlite3
from statistics import median

TARGETS = (60, 300)     # the owner's deadlines in seconds: the median's, and 95 percent's
_HEAD = re.compile("[0-9a-f]{40}|[0-9a-f]{64}")


def summary(seconds):
    """`{"count", "median", "p90", "p95", "max"}` of nonnegative durations in seconds, p90 and
    p95 by nearest rank; each but count is None without samples: unknown, never 0."""
    ranked = sorted(seconds)

    def rank(percent):
        return ranked[-(-percent * len(ranked) // 100) - 1] if ranked else None
    return {"count": len(ranked), "median": median(ranked) if ranked else None,
            "p90": rank(90), "p95": rank(95), "max": rank(100)}


def measure(db, since, until, now, project=None):
    """The changes of `db`, a history snapshot, first approved in [since, until) as seen at
    `now`, of only `project`'s runs (exactly their `suite_repository_id`) when it is named:
    `{"latencies": [...], "unfinished": [...], "completed": summary(latencies),
    "deadlines": {60: {"mature": n, "live": k}, 300: {...}}}`.  `latencies` are each finished
    change's seconds from approval to live, `unfinished` each other's age; a deadline's `mature`
    counts the changes at least that old, delivered or not, and `live` those of them live within
    it, so `mature - live` missed it.  None where the snapshot cannot say: reviews keeping no
    approval times, or a project asked of runs keeping no repository.
    """
    scope = " WHERE runs.suite_repository_id = ?" if project is not None else ""
    try:
        rows = db.execute("SELECT COALESCE(NULLIF(runs.change, ''), runs.run_id), runs.started_at, "
                          "runs.final_state, runs.live_at, reviews.approved_at, reviews.reviewed_head_sha "
                          f"FROM runs LEFT JOIN reviews USING (run_id){scope}",
                          () if project is None else (project,)).fetchall()
    except sqlite3.Error:
        return None
    first, live = {}, {}
    for change, started, state, live_at, approved, head in rows:
        if (isinstance(head, str) and _HEAD.fullmatch(head) and head.strip("0")
                and _within(started, approved, now)):
            first[change] = min(approved, first.get(change, approved))
        if state == "pass" and _within(started, live_at, now):
            live.setdefault(change, []).append(live_at)
    cohort = []     # (age, seconds to live or None) of each change
    for change, approved in first.items():
        if since <= approved < until:
            done = min((at for at in live.get(change, ()) if at >= approved), default=None)
            cohort.append((now - approved, None if done is None else done - approved))
    latencies = sorted(took for _, took in cohort if took is not None)
    return {"latencies": latencies, "unfinished": sorted(age for age, took in cohort if took is None),
            "completed": summary(latencies),
            "deadlines": {deadline: {"mature": sum(age >= deadline for age, _ in cohort),
                                     "live": sum(age >= deadline and took is not None and took <= deadline
                                                 for age, took in cohort)}
                          for deadline in TARGETS}}


def _within(start, at, now):
    """Whether `at` is a moment of its run, from its positive `start` through `now`: null,
    corrupt or future evidence is not."""
    return all(isinstance(value, (int, float)) for value in (start, at)) and 0 < start <= at <= now
