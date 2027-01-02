"""Time each change once to verified live.  `from_handoff` starts at the first handoff
and `measure` starts at the first review approval.

Both clocks follow a change (`runs.change`, else the run's own id) across all attempts and
heads to the first passing attempt verified live at or after the start.  Without proof by
`now` the change stays unfinished and misses every deadline it has reached.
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
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    except sqlite3.Error:
        return None
    # A run can keep its first approval even when the review never finished or was overturned.
    first = ", first_approved_at, first_approved_head" if {
        "first_approved_at", "first_approved_head"} <= columns else ""
    own = f" UNION ALL SELECT run_id{first} FROM attempts" if first else ""
    events = ("SELECT run_id, at FROM (SELECT run_id, approved_at AS at, reviewed_head_sha AS head "
              f"FROM reviews{own}) WHERE {GIT_ID.format('head')}")
    return _measure(db, since, until, now, project, first, events)


def from_handoff(db, since, until, now, project=None):
    """As `measure`, from the first handoff even if never approved.  PRs arrive with code
    ready to check.  A snapshot lacking run kinds or phases gives no measurement."""
    # open_step closes executor and opens done-when at the same instant.  Either alone
    # could be a checkpoint or a repair's preflight.
    prs = "('PR', 'seat PR')"
    events = (f"SELECT run_id, started_at AS at FROM attempts WHERE kind IN {prs} "
              "UNION ALL SELECT e.run_id, d.started_at FROM phases e JOIN phases d "
              "ON d.run_id = e.run_id AND d.started_at = e.ended_at "
              "JOIN attempts r ON r.run_id = e.run_id "
              "WHERE e.phase = 'executor' AND d.phase = 'done-when' "
              f"AND typeof(r.kind) = 'text' AND r.kind <> '' AND r.kind NOT IN {prs} "
              "AND e.started_at BETWEEN r.started_at AND e.ended_at AND d.started_at < 9e999")
    return _measure(db, since, until, now, project, ", kind", events)


def _measure(db, since, until, now, project, extra, events):
    """Take the first of `events` (run_id, at) per change before applying the window."""
    scope = " AND suite_repository_id = :project" if project is not None else ""
    try:
        live = proven(db)
        proof = ", final_state, live_at, finished_at, merge_sha" if live else ""
        # the window's changes' live moments, joined once to their first events: a correlated
        # MIN would read every attempt again for each change, and only these attempts' probes
        # are read; a history lacking merges or probes proves none live, keeping the cohort
        tail = (f", lives AS (SELECT firsts.id, {live} AS live "
                f"FROM firsts JOIN attempts ON {CHANGE} = firsts.id "
                "WHERE live_at >= began) "
                "SELECT began, MIN(live) FROM firsts "
                "LEFT JOIN lives ON lives.id = firsts.id GROUP BY firsts.id"
                if live else " SELECT began, NULL FROM firsts")
        rows = db.execute(
            f"WITH attempts AS (SELECT run_id, started_at, change{proof}{extra} "
            f"FROM runs WHERE abs(started_at) < 9e999{scope}), "
            f"events AS ({events}), "
            f"firsts AS (SELECT {CHANGE} AS id, MIN(at) AS began "
            "FROM attempts JOIN events USING (run_id) WHERE at > 0 "
            "AND at BETWEEN attempts.started_at AND :now GROUP BY id "
            f"HAVING began >= :since AND began < :until){tail}",
            {"project": project, "since": since, "until": until, "now": now}).fetchall()
    except sqlite3.Error:
        return None
    cohort = [(now - began, None if live is None else live - began) for began, live in rows]
    latencies = sorted(took for _, took in cohort if took is not None)
    return {"latencies": latencies, "unfinished": sorted(age for age, took in cohort if took is None),
            "completed": summary(latencies),
            "deadlines": {deadline: {"mature": sum(age >= deadline for age, _ in cohort),
                                     "live": sum(age >= deadline and took is not None and took <= deadline
                                                 for age, took in cohort)}
                          for deadline in TARGETS}}
