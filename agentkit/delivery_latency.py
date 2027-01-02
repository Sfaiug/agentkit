"""Time each change once to verified live.  `from_handoff` starts at the first handoff
and `measure` starts at the first review approval.

Both clocks follow a change (`runs.change`, else the run's own id) across all attempts and
heads to the first passing attempt verified live at or after the start.  Without proof by
`now` the change stays unfinished and misses every deadline it has reached.
"""

import math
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
# open_step closes executor and opens done-when at the same instant.  Either alone could be a
# checkpoint or a repair's preflight.
_PRS = "('PR', 'seat PR')"
_HANDOFF_EVENTS = (
    f"SELECT run_id, started_at AS at FROM attempts WHERE kind IN {_PRS} "
    "UNION ALL SELECT e.run_id, d.started_at FROM phases e JOIN phases d "
    "ON d.run_id = e.run_id AND d.started_at = e.ended_at "
    "JOIN attempts r ON r.run_id = e.run_id "
    "WHERE e.phase = 'executor' AND d.phase = 'done-when' "
    f"AND typeof(r.kind) = 'text' AND r.kind <> '' AND r.kind NOT IN {_PRS} "
    "AND e.started_at BETWEEN r.started_at AND e.ended_at AND d.started_at < 9e999")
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


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _table_columns(db, table):
    try:
        return _columns(db, table)
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise
        return set()


def _approval_events(columns):
    # A run can keep its first approval even when the review never finished or was overturned.
    first = ", first_approved_at, first_approved_head" if {
        "first_approved_at", "first_approved_head"} <= columns else ""
    own = f" UNION ALL SELECT run_id{first} FROM attempts" if first else ""
    events = ("SELECT run_id, at FROM (SELECT run_id, approved_at AS at, reviewed_head_sha AS head "
              f"FROM reviews{own}) WHERE {GIT_ID.format('head')}")
    return first, events


def proven_checks(db, extra=()):
    """The indexed `checks` table expression when `db` holds merge and live-probe columns, else None."""
    runs, checks = _columns(db, "runs"), _columns(db, "checks")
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


def _report(rows, now):
    cohort = [(now - began, None if live is None else live - began) for began, live in rows]
    latencies = sorted(took for _, took in cohort if took is not None)
    return {"latencies": latencies, "unfinished": sorted(age for age, took in cohort if took is None),
            "completed": summary(latencies),
            "deadlines": {deadline: {"mature": sum(age >= deadline for age, _ in cohort),
                                     "live": sum(age >= deadline and took is not None and took <= deadline
                                                 for age, took in cohort)}
                          for deadline in TARGETS}}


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
        columns = _columns(db, "runs")
    except sqlite3.Error:
        return None
    first, events = _approval_events(columns)
    return _measure(db, since, until, now, project, first, events)


def from_handoff(db, since, until, now, project=None):
    """As `measure`, from the first handoff even if never approved.  PRs arrive with code
    ready to check.  A snapshot lacking run kinds or phases gives no measurement."""
    return _measure(db, since, until, now, project, ", kind", _HANDOFF_EVENTS)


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
    return _report(rows, now)


def weeks(db, now, week):
    """Both clocks across the current and previous `week`s ending at `now`, in one read of live
    proof when the snapshot supports both clocks: `(approvals, handoffs)`, each `[current,
    previous]` matching `measure` and `from_handoff` on `[now - week, inf)` and
    `[now - 2*week, now - week)`."""
    if isinstance(week, bool) or not week > 0:
        raise ValueError("week must be positive")
    current, previous = now - week, now - 2 * week
    try:
        runs = _table_columns(db, "runs")
        reviews = _table_columns(db, "reviews")
        phases = _table_columns(db, "phases")
    except sqlite3.Error:
        return [None, None], [None, None]
    runs_ci = {col.lower() for col in runs}
    have_approvals = {"run_id", "started_at", "change"} <= runs_ci and {
        "run_id", "approved_at", "reviewed_head_sha"} <= {col.lower() for col in reviews}
    have_handoffs = {"run_id", "started_at", "change", "kind"} <= runs_ci and {
        "run_id", "phase", "started_at", "ended_at"} <= {col.lower() for col in phases}
    if not (have_approvals and have_handoffs):
        return (
            [measure(db, current, math.inf, now), measure(db, previous, current, now)]
            if have_approvals else [None, None],
            [from_handoff(db, current, math.inf, now), from_handoff(db, previous, current, now)]
            if have_handoffs else [None, None],
        )
    first, approval_events = _approval_events(runs)
    try:
        live = proven(db)
        proof = ", final_state, live_at, finished_at, merge_sha" if live else ""
        a_min = "MIN(CASE WHEN clock = 0 THEN at END)"
        h_min = "MIN(CASE WHEN clock = 1 THEN at END)"
        # Prove each relevant attempt once across both clocks, then keep per clock only attempts
        # whose receipt (`live_at`, not the later proof end) is at or after that clock's start.
        tail = (f", lives AS (SELECT firsts.id, attempts.live_at, {live} AS live "
                f"FROM firsts JOIN attempts ON {CHANGE} = firsts.id "
                "WHERE attempts.live_at >= firsts.a OR attempts.live_at >= firsts.h) "
                "SELECT firsts.a, MIN(CASE WHEN lives.live_at >= firsts.a THEN lives.live END), "
                "firsts.h, MIN(CASE WHEN lives.live_at >= firsts.h THEN lives.live END) "
                "FROM firsts LEFT JOIN lives ON lives.id = firsts.id GROUP BY firsts.id"
                if live else " SELECT a, NULL, h, NULL FROM firsts")
        rows = db.execute(
            f"WITH attempts AS (SELECT run_id, started_at, change{proof}{first}, kind "
            "FROM runs WHERE abs(started_at) < 9e999), "
            f"events AS (SELECT 0 AS clock, run_id, at FROM ({approval_events}) "
            f"UNION ALL SELECT 1 AS clock, run_id, at FROM ({_HANDOFF_EVENTS})), "
            f"firsts AS (SELECT {CHANGE} AS id, "
            f"CASE WHEN {a_min} >= :previous AND {a_min} < 9e999 THEN {a_min} END AS a, "
            f"CASE WHEN {h_min} >= :previous AND {h_min} < 9e999 THEN {h_min} END AS h "
            "FROM attempts JOIN events USING (run_id) WHERE at > 0 "
            "AND at BETWEEN attempts.started_at AND :now GROUP BY id "
            f"HAVING a IS NOT NULL OR h IS NOT NULL){tail}",
            {"previous": previous, "now": now}).fetchall()
    except sqlite3.Error:
        return [None, None], [None, None]
    approvals, handoffs = ([], []), ([], [])
    for a_began, a_live, h_began, h_live in rows:
        if a_began is not None:
            approvals[0 if a_began >= current else 1].append((a_began, a_live))
        if h_began is not None:
            handoffs[0 if h_began >= current else 1].append((h_began, h_live))
    return ([_report(week_rows, now) for week_rows in approvals],
            [_report(week_rows, now) for week_rows in handoffs])
