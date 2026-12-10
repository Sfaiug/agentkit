"""The tasks and seats' own changes of the last 30 days, counted in one pass over one reading of
the history: tasks by the team that did them (the orchestrator that wrote a task, the executor
that built it and the reviewer that reviewed it, each a model at an effort on the harness and
model id its run recorded) and by its crew (the same by name and effort alone), by their size,
by the issues their first review found and by the review rounds they went through; own changes by
their size.  Each is counted in every view it has a value for.  It hides which runs are a task
or an own change, and how one launched again counts once: a task is a run of kind `task` that
ended with a verdict of the work (`record.JUDGED`), together with every later run of its change,
however it ended or while it runs (a relaunch from its kept branch carries the change on,
`runs.change`), one task of the team of its first run, counted where that run ended; an own
change is the same of kind `seat PR`.  A run of another kind (a follow-up, a repair) is neither,
an own change is no task, and a task written again under a new title is a new task: what links it
to the one before it is their first run's plan line under the same session (`runs.plan_line`,
`plan.link`, `runs.session`), which `seats` counts as one outcome.
"""

from fractions import Fraction
import math
from statistics import median
import time

from . import history, record

# A release is judged on its recent work, done under the limits in force now; an older run stays
# in the history, outside every count here.
WINDOW = 30 * 86400
ROLES = ("orchestrator", "executor", "reviewer")
USAGE_ROLES = ("executor", "reviewer")
# What a team's tasks spent, in hours: each the sum of these columns over every run of them
HOURS = {"build": ("executor_seconds",), "review": ("reviewer_seconds",),
         "checks": ("done_when_seconds",),
         "waiting": tuple(f"{wait}_wait_seconds" for wait in history.WAITS)}
# The lines a row of the tasks by size spans: the owner sets a task's most lines by the hundred
SIZE = 100
# The lines a row of the own changes by size spans: the owner sets a seat's most lines by 25
OWN_SIZE = 25
# Each team's and crew's breakdowns, summed across any set of them by `summed`: (list name,
# bucket key, summed count fields)
VIEWS = (("sizes", "upto", ("tasks", "live", "lines_live")),
         ("first_issues", "issues", ("tasks", "first_run", "live")),
         ("rounds", "rounds", ("tasks", "first_run", "live")))


def _whole(value, low=0):
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _judged(runs, kind, since, until):
    """`runs` from its first judged run of `kind`, when that run ended in [since, until]; else
    None."""
    start = next((at for at, row in enumerate(runs) if row.get("kind") == kind
                  and row["final_state"] in record.JUDGED), None)
    if start is None or not since <= (runs[start]["finished_at"] or 0) <= until:
        return None
    return runs[start:]


def _size(runs):
    """The most lines a first review of one of `runs` read; None where none kept a size."""
    return max((row["first_review_lines"] for row in runs
                if row.get("first_review_lines") is not None), default=None)


def _upto(size, step):
    """The least multiple of `step` no less than `size`, `step` for 0."""
    return max(1, (size + step - 1) // step) * step


def _hours(runs, columns):
    """The hours `runs` recorded in `columns`, their seconds summed as `Fraction` sums them, so
    any grouping adds up the same; None, unknown, where one holds no finite number, as a REAL
    column a sum overflowed holds."""
    seconds = [row.get(column) or 0 for row in runs for column in columns]
    return sum(map(Fraction, seconds)) / 3600 if all(map(math.isfinite, seconds)) else None


def total(hours):
    """`hours`, each exact or None (`_hours`), summed exactly; None where any is: an hour unknown
    leaves every sum holding it unknown, never a part of it."""
    hours = list(hours)
    return None if None in hours else sum(hours)


def _add_work(count, runs, usage):
    """Add the hours (`_hours`) and worker usage of every run in `runs` into `count`."""
    for part, columns in HOURS.items():
        count["hours"][part] = total([count["hours"][part], _hours(runs, columns)])
    _add_runs(count["usage"], runs, usage)


def _add_runs(to, runs, usage):
    """Add the worker usage of every run in `runs` into `to`, a row's `usage`."""
    for row in runs:
        for role in USAGE_ROLES:
            if (used := usage.get((row["run_id"], role))) is not None:
                _add_usage(to[role], used)


def _add_usage(to, used):
    """Add `used`, `week_meters.run_usage`'s `(points, unrated)`, into one role's
    `{"points": {provider: {plan: Fraction}}, "unrated": tokens}`."""
    points, unrated = used
    to["unrated"] += unrated
    for (provider, plan), value in points.items():
        if value:
            plans = to["points"].setdefault(provider, {})
            plans[plan] = plans.get(plan, Fraction(0)) + value


def _unused():
    """A row's `usage`, before its tasks add theirs."""
    return {role: {"points": {}, "unrated": 0} for role in (*USAGE_ROLES, "orchestrator")}


def _bucket(fields):
    """One row of a breakdown (`VIEWS`) or `own_sizes`, before its tasks add theirs."""
    return {**dict.fromkeys(fields, 0), "hours": dict.fromkeys(HOURS, 0), "usage": _unused()}


def _team(roles):
    """A team's row, before its tasks add theirs: `roles`, {role: who did it}."""
    return {**roles, "tasks": 0, "first_run": 0, "live": 0, "first_pass": 0, "reviews": 0,
            "issues": 0, "disputed": 0, "taken_back": 0, "hours": dict.fromkeys(HOURS, 0),
            "usage": _unused(), "usage_live": _unused(), **{view: {} for view, *_ in VIEWS}}


def _orchestrated(team, by_seat, wrote):
    """Add into `team`'s `usage` of its orchestrator's entry of `by_seat` (`_seat`) its tasks over
    those `wrote` counts of that entry, into its `usage_live` the same by its tasks live over its
    tasks (`_share`), and into each row of its `VIEWS` by that row's tasks over its tasks, turning
    each view from `{bucket: row}` into its sorted list."""
    seat = _seat(team["orchestrator"]["name"], team["orchestrator"]["effort"])
    used = _share(by_seat.get(seat, ({}, 0)), Fraction(team["tasks"], wrote[seat]))
    _add_usage(team["usage"]["orchestrator"], used)
    _add_usage(team["usage_live"]["orchestrator"],
               _share(used, Fraction(team["live"], team["tasks"])))
    for view, key, _ in VIEWS:
        for count in team[view].values():
            _add_usage(count["usage"]["orchestrator"],
                       _share(used, Fraction(count["tasks"], team["tasks"])))
        team[view] = [{key: bucket, **count} for bucket, count in sorted(team[view].items())]


def summed(teams):
    """{"sizes", "first_issues", "rounds"} summed exactly over `teams`, each holding those three
    lists as `counted` builds them on `teams` and `crews`."""
    grouped = {view: {} for view, *_ in VIEWS}
    for team in teams:
        for view, key, fields in VIEWS:
            buckets = grouped[view]
            for row in team[view]:
                acc = buckets.setdefault(row[key], _bucket(fields))
                for field in fields:
                    acc[field] += row[field]
                for part in HOURS:
                    acc["hours"][part] = total([acc["hours"][part], row["hours"][part]])
                for role, to in acc["usage"].items():
                    used = row["usage"][role]
                    to["unrated"] += used["unrated"]
                    for provider, plans in used["points"].items():
                        for plan, value in plans.items():
                            if value:
                                kept = to["points"].setdefault(provider, {})
                                kept[plan] = kept.get(plan, 0) + value
    return {view: [{key: bucket, **count} for bucket, count in sorted(grouped[view].items())]
            for view, key, _ in VIEWS}


def _share(used, share):
    """`used`, `(points, unrated)` as `_add_usage` takes it, times `share`, exact."""
    # Rounded at every share, the same tasks grouped two ways would add up to two totals.  The
    # owner, 24 Nov 2026: "all spend we do shall flow in the calcualtion and correctly split
    # across the three roles. No token not taken into account."
    points, unrated = used
    return {plan: value * share for plan, value in points.items()}, unrated * share


def sum_usage(by_run):
    """{role: {"points": {provider: {plan: Fraction}}, "unrated": tokens}} for `executor` and
    `reviewer`, summed exactly from `by_run`, `week_meters.run_usage`'s; a plan with none not
    named."""
    out = {role: {"points": {}, "unrated": 0} for role in USAGE_ROLES}
    for (_, role), used in by_run.items():
        if role in out:
            _add_usage(out[role], used)
    return out


def own_work(seconds=(), gaps=(), tried=0, lived=0):
    """{"turns", "turn_seconds", "checks", "gaps", "outcomes", "outcomes_live"} of the own turns
    taking `seconds`, the done checks finding `gaps` and the outcomes `tried`, `lived` of them
    live: the turns, the median of their seconds (None with none), the checks, their whole gaps
    summed, and the outcomes and those live."""
    return {"turns": len(seconds), "turn_seconds": median(seconds) if seconds else None,
            "checks": len(gaps), "gaps": sum(gap for gap in gaps if _whole(gap)),
            "outcomes": tried, "outcomes_live": lived}


def sum_seats(by_seat, work, outcomes=None):
    """([{"name", "effort", "points", "unrated", "turns", "turn_seconds", "checks", "gaps",
    "outcomes", "outcomes_live"}], {"points", "unrated"}) from `by_seat`,
    `week_meters.seat_usage`'s, `work`, {(orchestrator, effort): ([each own turn's seconds],
    [each done check's gaps])}, and `outcomes`, {(orchestrator, effort): (outcomes,
    outcomes_live)}: one entry per key of any of them, those of usage most points first (all
    plans summed), then name and effort, null last, with its `own_work`; and the usage's exact
    sum."""
    outcomes = outcomes or {}
    total = {"points": {}, "unrated": 0}
    rows = []
    for name, effort in sorted(
            by_seat.keys() | work.keys() | outcomes.keys(),
            key=lambda key: (key not in by_seat,
                             -sum(by_seat.get(key, ({}, 0))[0].values(), Fraction(0)),
                             key[0] is None, key[0] or "", key[1] is None, key[1] or "")):
        used = by_seat.get((name, effort), ({}, 0))
        row = {"name": name, "effort": effort, "points": {}, "unrated": 0,
               **own_work(*work.get((name, effort), ((), ())),
                          *outcomes.get((name, effort), (0, 0)))}
        _add_usage(row, used)
        _add_usage(total, used)
        rows.append(row)
    return rows, total


def recorded(effort):
    """A team's effort, None where it names none or a blank one."""
    return effort if isinstance(effort, str) and effort.strip() else None


def _seat(name, effort):
    """The key of `week_meters.seat_usage` that the own turns of orchestrator `name` at `effort`
    are kept under, whatever harness and model it ran: neither its name nor its effort where it
    has none recorded (`seat_tokens.orchestrating`)."""
    return (None, None) if recorded(effort) is None else (name, effort)


def counted(usage=None, seats=None, *, until=None, with_own=False):
    """{"since", "until", "teams", "crews", "sizes", "own_sizes", "first_issues", "rounds",
    "usage", "seats"}: the window; per team, most tasks first, each role's {"name", "effort",
    "harness", "model"} as its first run's row names them (the reviewer's effort its first
    review's, else the row's where the run never reached a review), and per crew the same of each
    role's {"name", "effort"} alone, each with its tasks, those
    whose first run merged (`history.merged`), those any of whose runs merged (`live`), those
    whose first run's first review (first written of its lowest round) was round 1 with verdict
    `PASS` (`first_pass`), the `reviews` rows with a round above zero over every run of them
    (`reviews`), their non-negative `blocking` summed (`issues`), the `findings` rows of those
    runs whose `outcome` is a text (`disputed`) and of them those `conceded` or `dropped`
    (`taken_back`), the hours every run of them spent, exact (`HOURS`), and the `usage`
    (`week_meters.run_usage`'s) every run of them took by role, summed exactly, however it ended
    or while it runs, and of its orchestrator's entry of `seats`' usage (`_seat`) its tasks over
    those of every crew of that entry (`orchestrator`, `_share`), and, a team's or crew's alone,
    the same of its tasks live (`usage_live`), its `orchestrator` its own by those over its tasks
    (`_share`), and its own `sizes`, `first_issues` and `rounds` over its tasks alone: per `SIZE`
    lines, smallest first, the tasks whose size is at most `upto` and over `upto` less SIZE,
    `lines_live` the sizes of those live summed, `orchestrator` its own by those over its tasks
    (`_share`); per number of `blocking` issues its first run's first review found, fewest first,
    the tasks whose first review holds a non-negative whole `blocking`, with `first_run` and no
    `lines_live`, `orchestrator` shared the same way; per number of rounds a task went through,
    the highest round among the reviews `reviews` counts of each run of it summed, fewest first,
    the tasks with one; at the top level, `sizes`, `first_issues` and `rounds` are `summed` over
    every team; per `OWN_SIZE` lines, smallest first, the same of the own changes (`changes`,
    `live`, `lines_live`, `hours`, `usage`), `usage.orchestrator` holding nothing; `usage` over
    every run (`executor`, `reviewer`) and seat (`orchestrator`); and `seats`, per orchestrator
    and effort (`sum_seats`), with the own turns, done checks and outcomes of each, those of no
    effort under `_seat`'s: an outcome is the counted tasks whose first run names one plan line
    under one session, owned by its earliest task's orchestrator and effort, live where any of
    its tasks went live.  `seats` is `week_meters.seat_usage`'s `(usage, turns, checks)`."""
    until = time.time() if until is None else until
    since = until - WINDOW
    usage = usage or {}
    changes = {}
    for row in history.changes_since(since):
        changes.setdefault(row.get("change") or row["run_id"], []).append(row)
    reviewed, first_efforts, disputes = history._reviews_read()
    # own_teams: as `teams` but with the first review's effort alone (None where never reviewed),
    # and the `outcomes` its tasks touched, {(session, line): (earliest at, lived by any task)}
    teams, crews, own_teams, own_sizes, by_line = {}, {}, {}, {}, {}
    for change, runs in changes.items():
        # the run a change is named for began it, whatever start a relaunch ties with; a change
        # comes whole, so a task or own change whose first run ended outside the window, or
        # recorded no end, takes its relaunches out with it
        runs.sort(key=lambda row: (row["run_id"] != change, row.get("started_at") or 0,
                                   row["run_id"]))
        if (own := _judged(runs, "seat PR", since, until)) and (size := _size(own)) is not None:
            live = any(map(history.merged, own))
            count = own_sizes.setdefault(_upto(size, OWN_SIZE),
                                         _bucket(("changes", "live", "lines_live")))
            count["changes"] += 1
            count["live"] += live
            count["lines_live"] += size * live
            _add_work(count, own, usage)
        if not (task := _judged(runs, "task", since, until)):
            continue
        by_run = [[row for row in reviewed.get(run["run_id"], ()) if _whole(row.get("round"), 1)]
                  for run in task]
        first_review = min(by_run[0], key=lambda row: row["round"], default=None)
        reviewed_effort = first_efforts.get(task[0]["run_id"])
        first = {**task[0], "reviewer_effort": first_efforts.get(
            task[0]["run_id"], task[0].get("reviewer_effort"))}
        named = {role: {"name": first.get(role), "effort": first.get(f"{role}_effort")}
                 for role in ROLES}
        roles = {role: {**did, "harness": first.get(f"{role}_harness"),
                        "model": first.get(f"{role}_model")} for role, did in named.items()}
        # a task whose first run never reached a review has no reviewer effort in `own`, even
        # where runs.reviewer_effort kept the assigned one, so it stays in its builder's row under
        # the reviewer it was assigned without counting as a review at an effort never run
        own_roles = {**roles, "reviewer": {**roles["reviewer"], "effort": reviewed_effort}}
        own_key = repr(own_roles)
        # a task counts in its team, in its crew of names and efforts alone, and in its own team
        both = [teams.setdefault(repr(roles), _team(roles)),
                crews.setdefault(repr(named), _team(named)),
                own_teams.setdefault(own_key, {**_team(own_roles), "outcomes": {}})]
        first_merged = history.merged(task[0])
        live = first_merged or any(map(history.merged, task[1:]))
        size = _size(task)
        upto = None if size is None else _upto(size, SIZE)
        issues = first_review and first_review.get("blocking")
        # each run numbers its rounds from 1, a relaunch too (`run.py` starts its
        # `round_summaries` empty): a task sent back after three and relaunched for two went five
        went = sum(max((row["round"] for row in rows), default=0) for rows in by_run) or None
        for team in both:
            team["first_run"] += first_merged
            team["first_pass"] += bool(first_review and first_review["round"] == 1
                                       and first_review.get("verdict") == "PASS")
            team["reviews"] += sum(map(len, by_run))
            team["issues"] += sum(row["blocking"] for rows in by_run for row in rows
                                  if _whole(row.get("blocking")))
            for row in task:
                disputed, taken_back = disputes.get(row["run_id"], (0, 0))
                team["disputed"] += disputed
                team["taken_back"] += taken_back
            if live:
                _add_runs(team["usage_live"], task, usage)
            counts = [team]
            if upto is not None:
                counts.append(team["sizes"].setdefault(upto, _bucket(VIEWS[0][2])))
                counts[-1]["lines_live"] += size * live
            for (view, _, fields), bucket in zip(VIEWS[1:], (issues, went)):
                if _whole(bucket):
                    counts.append(team[view].setdefault(bucket, _bucket(fields)))
                    counts[-1]["first_run"] += first_merged
            for count in counts:
                count["tasks"] += 1
                count["live"] += live
                _add_work(count, task, usage)
        # grouped by the recorded `runs.session`, never live rename pointers
        # (`config.resolve_session`): `orch.forget_seat` drops those pointers and a reused name
        # re-points them, so reading live state would change historical 30-day counts
        if (session := recorded(first.get("session"))) and (line := recorded(first.get("plan_line"))):
            started = first.get("started_at")
            at = (started if isinstance(started, (int, float)) and not isinstance(started, bool)
                  else first["finished_at"], first["finished_at"], first["run_id"])
            seat = _seat(**named["orchestrator"])
            if (outcome := by_line.get((session, line))) is None:
                by_line[session, line] = [at, seat, live, {own_key: at}]
            else:
                if at < outcome[0]:
                    outcome[0], outcome[1] = at, seat
                outcome[2] = outcome[2] or live
                if own_key not in outcome[3] or at < outcome[3][own_key]:
                    outcome[3][own_key] = at
    by_seat, turns, checks = seats or ({}, (), ())
    # a seat's turn belongs to no task, so an orchestrator's divides evenly over the tasks it
    # wrote, and a team's over its sizes, first-review issue counts and rounds
    wrote = {}
    for crew in crews.values():
        seat = _seat(**crew["orchestrator"])
        wrote[seat] = wrote.get(seat, 0) + crew["tasks"]
    for team in (*teams.values(), *crews.values(), *own_teams.values()):
        _orchestrated(team, by_seat, wrote)
    work = {}       # {seat: ([each own turn's seconds], [each done check's gaps])}
    for at, found in enumerate((turns, checks)):
        for name, effort, value in found:
            work.setdefault(_seat(name, effort), ([], []))[at].append(value)
    outcomes = {}   # {seat: [outcomes, outcomes_live]}
    for key, (_, seat, lived, seen) in by_line.items():
        tried = outcomes.setdefault(seat, [0, 0])
        tried[0] += 1
        tried[1] += lived
        for own_key, at in seen.items():
            own_teams[own_key]["outcomes"][key] = (at, lived)
    seat_rows, orch_usage = sum_seats(by_seat, work, outcomes)
    team_rows = sorted(teams.values(), key=lambda team: -team["tasks"])
    result = {"since": since, "until": until,
              "teams": team_rows,
              "crews": sorted(crews.values(), key=lambda crew: -crew["tasks"]),
              **summed(team_rows),
              "own_sizes": [{"upto": upto, **count} for upto, count in sorted(own_sizes.items())],
              "usage": {**sum_usage(usage), "orchestrator": orch_usage},
              "seats": seat_rows}
    if with_own:    # and the `work` the seats' rows are made of
        return result, sorted(own_teams.values(), key=lambda team: -team["tasks"]), work
    return result
