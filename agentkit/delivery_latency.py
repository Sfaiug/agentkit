"""How long a change takes from its first review approval to verified live, against the owner's
targets: a median of at most a minute, and 95 percent live within five minutes.

The cohort counts each change once (`runs.change`, else a run's own id; never its folder, head,
plan or pull request) from its earliest timed approval across all its attempts and heads, even
one a later round overturned or whose review never finished (a run's first, kept as ak stood
behind it), through every repair, retry and deployment, to the first verified live moment of a
passing attempt at or after it.  A change without one by `now` is unfinished:
its age counts against every target it has passed.  Read from a history snapshot's `runs` and
`reviews` alone, it cannot know an approval recorded without its time (an older install's, which
gives no measurement at all), nor a change live that ak never verified live (a project without
a real `health:`), which stays unfinished.
"""

import sqlite3
from statistics import median

TARGETS = (60, 300)     # the owner's deadlines in seconds: the median's, and 95 percent's
# A run's change, else its own id; read by SQLite alone, as is every value of a row, since Python
# fails a whole read on one value of undecodable text.
CHANGE = "COALESCE(NULLIF(attempts.change, ''), attempts.run_id)"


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

    An attempt is evidence only from a finite start (SQLite reads 9e999 as infinity): its
    approval on a nonzero 40 or 64 digit hex text head at a positive moment from its start through
    `now`, and its live moment from its start through `now` once it passed.  SQLite orders every
    number before any text or blob, so `<= :now` refuses a time of either; `length` ends a value
    at a NUL, where `trim` reads it whole in any encoding.
    """
    scope = " AND suite_repository_id = :project" if project is not None else ""
    try:
        # a run's own first approval is one more to weigh, where its history keeps one
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
        first = ", first_approved_at, first_approved_head" if {
            "first_approved_at", "first_approved_head"} <= columns else ""
        own = f" UNION ALL SELECT run_id{first} FROM attempts" if first else ""
        # each change's live moments joined once to its first approval: a correlated MIN would
        # read every attempt again for each change
        rows = db.execute(
            f"WITH attempts AS (SELECT run_id, started_at, change, final_state, live_at{first} "
            f"FROM runs WHERE abs(started_at) < 9e999{scope}), "
            "approvals AS (SELECT run_id, approved_at AS at, reviewed_head_sha AS head "
            f"FROM reviews{own}), "
            f"firsts AS (SELECT {CHANGE} AS id, MIN(at) AS approved "
            "FROM attempts JOIN approvals USING (run_id) "
            "WHERE typeof(head) = 'text' AND length(head) IN (40, 64) "
            "AND trim(head, '0123456789abcdefABCDEF') = '' AND trim(head, '0') <> '' AND at > 0 "
            "AND at BETWEEN attempts.started_at AND :now GROUP BY id), "
            f"lives AS (SELECT DISTINCT {CHANGE} AS id, live_at FROM attempts "
            "WHERE final_state = 'pass' AND live_at BETWEEN started_at AND :now) "
            "SELECT approved, MIN(live_at) FROM firsts "
            "LEFT JOIN lives ON lives.id = firsts.id AND live_at >= approved "
            "WHERE approved >= :since AND approved < :until GROUP BY firsts.id",
            {"project": project, "since": since, "until": until, "now": now}).fetchall()
    except sqlite3.Error:
        return None
    cohort = [(now - approved, None if live is None else live - approved) for approved, live in rows]
    latencies = sorted(took for _, took in cohort if took is not None)
    return {"latencies": latencies, "unfinished": sorted(age for age, took in cohort if took is None),
            "completed": summary(latencies),
            "deadlines": {deadline: {"mature": sum(age >= deadline for age, _ in cohort),
                                     "live": sum(age >= deadline and took is not None and took <= deadline
                                                 for age, took in cohort)}
                          for deadline in TARGETS}}
