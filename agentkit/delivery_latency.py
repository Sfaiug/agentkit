"""How long a change takes from its first review approval to verified live, against the owner's
targets: a median of at most a minute, and 95 percent live within five minutes.

The cohort counts each change once (`runs.change`, else a run's own id; never its folder, head,
plan or pull request) from its earliest timed approval across all its attempts and heads, even
one a later round overturned or whose review never finished (a run's first, kept as ak stood
behind it), through every repair, retry and deployment, to the first verified live moment of a
passing attempt at or after it.  A change without one by `now` is unfinished:
its age counts against every target it has passed.  An attempt is live only with its receipt, a
real merge, and a passing `health` probe of that run and merge completed after its finish by
`now`, timed no earlier than either receipt or probe (an older follower stamped the probe's
start); a bare receipt, or a history lacking merges or probes, stays unfinished.  Read from a
history snapshot's `runs`, `reviews` and `checks` alone, it cannot know an approval recorded
without its time (an older install's, which gives no measurement at all), nor a change live that
ak never verified live (a project without a real `health:`), which stays unfinished.
"""

import sqlite3
from statistics import median

from . import history

TARGETS = (60, 300)     # the owner's deadlines in seconds: the median's, and 95 percent's
# A run's change, else its own id; read by SQLite alone, as is every value of a row, since Python
# fails a whole read on one value of undecodable text.
CHANGE = "COALESCE(NULLIF(attempts.change, ''), attempts.run_id)"
# A real commit: nonzero 40 or 64 digit hex text.  `length` ends a value at a NUL, where `trim`
# reads it whole in any encoding.
GIT_ID = ("typeof({0}) = 'text' AND length({0}) IN (40, 64) "
          "AND trim({0}, '0123456789abcdefABCDEF') = '' AND trim({0}, '0') <> ''")
# An attempt's live moment, NULL unless it passed, finishing no earlier than its finite start, with
# a real merge and a receipt from its finish through `now`: the later of that receipt and the end
# of its first passing `health` check of that run and merge (in either case), after the run's
# finish and ending by `now` (so each moment finite); none without that check.  `{checks}` is the
# table read (`proven`).
HEALTH_PROOF = ("{checks} WHERE run_id = {run}.run_id AND kind = 'health' "
                "AND tree = {run}.merge_sha COLLATE NOCASE AND exit = 0 "
                f"AND {GIT_ID.format('tree')} AND {{run}}.finished_at <= started_at "
                "AND started_at <= finished_at AND finished_at <= {limit}")
PROVEN = (f"CASE WHEN attempts.final_state = 'pass' AND {GIT_ID.format('attempts.merge_sha')} "
          "AND abs(attempts.started_at) < 9e999 AND attempts.started_at <= attempts.finished_at "
          "AND attempts.finished_at <= attempts.live_at AND attempts.live_at <= :now "
          "THEN MAX(attempts.live_at, "
          f"(SELECT MIN(finished_at) FROM {HEALTH_PROOF.format(checks='{checks}', run='attempts', limit=':now')})) END")


def proven_checks(db, extra=()):
    """The indexed `checks` table expression when `db` holds merge and live-probe columns, else None."""
    runs = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    checks = {row[1] for row in db.execute("PRAGMA table_info(checks)")}
    if {"started_at", "final_state", "live_at", "finished_at", "merge_sha", *extra} <= runs and {
            "run_id", "kind", "tree", "exit", "started_at", "finished_at"} <= checks:
        return history._check_tables(db)[0]
    return None


def proven(db):
    """`PROVEN` reading `db`'s checks by run where indexed (`history._check_tables`); None where
    its history keeps no merges or probes, so proves nothing live."""
    checks = proven_checks(db)
    return PROVEN.format(checks=checks) if checks else None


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
    approval on a real commit (`GIT_ID`) at a positive moment from its start through `now`, and its
    live moment from its start through `now` once it passed, as `PROVEN` with a real merge and
    matching probe (none where history lacks them).  SQLite orders every number before any text or
    blob, so `<= :now` refuses a time of either.
    """
    scope = " AND suite_repository_id = :project" if project is not None else ""
    try:
        # a run's own first approval is one more to weigh, where its history keeps one
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
        first = ", first_approved_at, first_approved_head" if {
            "first_approved_at", "first_approved_head"} <= columns else ""
        own = f" UNION ALL SELECT run_id{first} FROM attempts" if first else ""
        live = proven(db)
        proof = ", final_state, live_at, finished_at, merge_sha" if live else ""
        # the window's changes' live moments, joined once to their first approvals: a correlated
        # MIN would read every attempt again for each change, and only these attempts' probes
        # are read; a history lacking merges or probes proves none live, keeping the cohort
        tail = (f", lives AS (SELECT firsts.id, {live} AS live "
                f"FROM firsts JOIN attempts ON {CHANGE} = firsts.id "
                "WHERE live_at >= approved) "
                "SELECT approved, MIN(live) FROM firsts "
                "LEFT JOIN lives ON lives.id = firsts.id GROUP BY firsts.id"
                if live else " SELECT approved, NULL FROM firsts")
        rows = db.execute(
            f"WITH attempts AS (SELECT run_id, started_at, change{proof}{first} "
            f"FROM runs WHERE abs(started_at) < 9e999{scope}), "
            "approvals AS (SELECT run_id, approved_at AS at, reviewed_head_sha AS head "
            f"FROM reviews{own}), "
            f"firsts AS (SELECT {CHANGE} AS id, MIN(at) AS approved "
            f"FROM attempts JOIN approvals USING (run_id) WHERE {GIT_ID.format('head')} AND at > 0 "
            "AND at BETWEEN attempts.started_at AND :now GROUP BY id "
            f"HAVING approved >= :since AND approved < :until){tail}",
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
