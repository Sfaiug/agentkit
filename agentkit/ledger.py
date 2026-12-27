"""The tasks and seats' own changes of the last 30 days, counted in one pass over one reading of
the history: tasks by the team that did them (the orchestrator that wrote a task, the executor
that built it and the reviewer that reviewed it, each a model at an effort on the harness and
model id its run recorded) and by its crew (the same by name and effort alone), by their size,
by the issues their first review found, by total review rounds and by extra rounds in one run.
Own changes count by size.  Each counts in every view it has a value for.  A task is a run of
kind `task` that ended with a verdict (`record.JUDGED`) and every later run of its change,
however it ended or while it runs (a relaunch from its kept branch carries the change on,
`runs.change`), one task of the team of its first run, counted where that run ended.  Earlier
attempts of the same kind that errored or were stopped count in its hours, usage, reviews, issues,
disputes, issues taken back, rounds and first review.  A change none of whose runs of the kind got a verdict is
a task of them all that did not merge once each has ended and one recorded work, counted where
the last ended.  An own change is the same of kind `seat PR`.  A run of another kind (a
follow-up, a repair) is neither, an own change is no task, and a task written again under a new
title is a new task: what links it to the one before it is their first run's plan line under the
same session (`runs.plan_line`, `plan.link`, `runs.session`), which `seats` counts as one outcome.
"""

from collections import Counter, defaultdict
from fractions import Fraction
import json
import math
from statistics import median
import time

from . import history, record
from .rates import Usage

# A release is judged on its recent work, done under the limits in force now; an older run stays
# in the history, outside every count here.
WINDOW = 30 * 86400
ROLES = ("orchestrator", "executor", "reviewer")
USAGE_ROLES = ("executor", "reviewer")
OWN_COUNTS = ("tasks", "live", "first_pass", "broke", "reviews", "issues", "disputed", "taken_back")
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
         ("rounds", "rounds", ("tasks", "first_run", "live")),
         ("extra_rounds", "rounds", ("tasks", "first_run", "live")))


def _whole(value, low=0):
    return isinstance(value, int) and not isinstance(value, bool) and value >= low


def _judged(runs, kind, since, until):
    """Return (task, spent).  If the first judged run of `kind` ended in [since, until],
    task starts there and spent prepends all earlier runs of `kind`.  With none judged,
    both contain every run of `kind` if all ended, the last in [since, until], and at least
    one recorded work.  Otherwise both are empty."""
    start = next((at for at, row in enumerate(runs) if row.get("kind") == kind
                  and row["final_state"] in record.JUDGED), None)
    if start is not None:
        task, ended = runs[start:], runs[start]["finished_at"] or 0
        spent = [row for row in runs[:start] if row.get("kind") == kind] + task
    else:
        # a change that never got a verdict spent what its runs did all the same, once none goes on
        task = spent = [row for row in runs if row.get("kind") == kind]
        if not all(row["final_state"] in record.ENDED for row in task) or not any(
                (row.get(column) or 0) > 0 for row in task for column in
                ("executor_seconds", "reviewer_seconds", "executor_tokens", "reviewer_tokens")):
            return [], []
        ended = max(row["finished_at"] or 0 for row in task)
    return (task, spent) if since <= ended <= until else ([], [])


def _merged(task):
    """(Whether the first run of `task`, as `_judged` gives it, merged, whether any did), each
    run's merge read once, as a receipt can go between two reads; one whose runs never got a
    verdict counts as one that did not merge, even where a stop landed after a merge."""
    if task[0]["final_state"] not in record.JUDGED:
        return False, False
    first = history.merged(task[0])
    return first, first or any(map(history.merged, task[1:]))


def _size(runs):
    """The most lines a first review of one of `runs` read; None where none kept a size."""
    return max((row["first_review_lines"] for row in runs
                if row.get("first_review_lines") is not None), default=None)


def _policy(run):
    """The limits `run` kept from its launch (`record.kept_policy`), none where unreadable."""
    try:
        return record.kept_policy({"policy": json.loads(run.get("policy") or "{}")})
    except (TypeError, ValueError, RecursionError):
        return {}


def _launches(task, team, share, reviewed, turns):
    """Split what a task's seat and its checks used evenly over its launches, as spent before."""
    share.append((planned := Usage(), planned))
    launches = [(run, policy) for run in task if run["kind"] == task[0]["kind"]
                and run["final_state"] in record.JUDGED and _whole(run.get("first_review_lines"))
                and (policy := _policy(run))]
    for run, policy in launches:
        run_id, last = run["run_id"], {}    # the last review of each round, a landing's too
        for row in filter(history.numbered_review, reviewed.get(run_id, ())):
            last[row["round"]] = row["verdict"], (run_id, row["review_id"]), row["round"] in last
        yield {**run, "team": team, "policy": record.policy_of({"policy": policy}),
               "rounds": [last[number] for number in sorted(last)],
               "took": [(-math.inf, planned, Fraction(1, len(launches))), *turns[run_id]]}


def _rounds(runs, by_run):
    """Total rounds and the most extra rounds in any one run. Only extras are absent at zero.
    A relaunch starts at round one with its own limit. Three rounds then two under a
    three-round limit count as five rounds and no extra rounds."""
    went = extra = 0
    for run, rows in zip(runs, by_run):
        rounds = max((row["round"] for row in rows), default=0)
        went += rounds
        limit = _policy(run).get("review_rounds")
        if rounds and _whole(limit, 1):
            extra = max(extra, rounds - limit)
    return went, extra or None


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


def _add_work(count, runs, usage, share):
    """Add the hours and usage of `runs` into `count`."""
    for part, columns in HOURS.items():
        count["hours"][part] = total([count["hours"][part], _hours(runs, columns)])
    _add_runs(count["usage"], runs, usage, share)


def _add_runs(to, runs, usage, share):
    """Add every run's worker usage now and count this row for the orchestrator's share, and its
    final checks' under `reviewer`, once we know everything the seat wrote."""
    share.append((to["orchestrator"], to["reviewer"]))
    for row in runs:
        for role in USAGE_ROLES:
            if (used := usage.get((row["run_id"], role))) is not None:
                to[role].add(used)


def _unused():
    """A row's `usage`, before its tasks add theirs."""
    return {role: Usage() for role in (*USAGE_ROLES, "orchestrator")}


def _bucket(fields):
    """A row's counts, hours and usage before its tasks add theirs."""
    return {**dict.fromkeys(fields, 0), "hours": dict.fromkeys(HOURS, 0), "usage": _unused()}


def _tasks(fields):
    """A row of tasks before they add theirs: `_bucket`'s, and what the own changes of the seats
    that wrote them took (`usage_own`)."""
    return {**_bucket(fields), "usage_own": _unused()}


def _team(roles):
    """A team's row, before its tasks add theirs: `roles`, {role: who did it}."""
    return {**roles, "first_run": 0, **_tasks(OWN_COUNTS), "usage_live": _unused(),
            **{view: {} for view, *_ in VIEWS}}


def summed(teams):
    """The lists in `VIEWS` summed exactly over `teams` as `counted` builds them."""
    grouped = {view: {} for view, *_ in VIEWS}
    for team in teams:
        for view, key, fields in VIEWS:
            buckets = grouped[view]
            for row in team[view]:
                acc = buckets.setdefault(row[key], _tasks(fields))
                for field in fields:
                    acc[field] += row[field]
                for part in HOURS:
                    acc["hours"][part] = total([acc["hours"][part], row["hours"][part]])
                for usage in ("usage", "usage_own"):
                    for role, to in acc[usage].items():
                        to.add(row[usage][role])
    return {view: [{key: bucket, **count} for bucket, count in sorted(grouped[view].items())]
            for view, key, _ in VIEWS}


def sum_usage(by_run):
    """{role: Usage} for `executor` and `reviewer`, summed exactly from `by_run`."""
    out = {role: Usage() for role in USAGE_ROLES}
    for (_, role), used in by_run.items():
        if role in out:
            out[role].add(used)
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
    "outcomes", "outcomes_live"}], Usage) from `by_seat`,
    `week_meters.seat_usage`'s, `work`, {(orchestrator, effort): ([each own turn's seconds],
    [each done check's gaps])}, and `outcomes`, {(orchestrator, effort): (outcomes,
    outcomes_live)}: one entry per key of any of them, those of usage most points first (all
    plans summed), then name and effort, null last, with its `own_work`; and the usage's exact
    sum."""
    outcomes = outcomes or {}
    total, empty = Usage(), Usage()
    rows = []
    for name, effort in sorted(
            by_seat.keys() | work.keys() | outcomes.keys(),
            key=lambda key: (key not in by_seat,
                             -by_seat.get(key, empty).points.total(),
                             key[0] is None, key[0] or "", key[1] is None, key[1] or "")):
        used = by_seat.get((name, effort), empty)
        rows.append({"name": name, "effort": effort, **used.as_json(),
                     **own_work(*work.get((name, effort), ((), ())),
                                *outcomes.get((name, effort), (0, 0)))})
        total.add(used)
    return rows, total


def recorded(value):
    """A recorded name, model or effort, None where missing or blank."""
    return value if isinstance(value, str) and value.strip() else None


def _seat(name, effort):
    """The key of `week_meters.seat_usage` that the own turns of orchestrator `name` at `effort`
    are kept under, whatever harness and model it ran: neither its name nor its effort where it
    has none recorded (`seat_tokens.orchestrating`)."""
    return (None, None) if recorded(effort) is None else (name, effort)


def _share(wrote, first, writer):
    """Who wrote this task or own change, its name and effort as recorded, and the rows that take
    its share of its seat's usage (`_seat`). A manual launch has no writer. An own change of no
    size takes a share even though it has no row."""
    rows = []
    if not (name := recorded(first.get(writer))):
        return None, rows
    effort = recorded(first.get(f"{writer}_effort"))
    wrote[_seat(name, effort)].append((recorded(first.get("orchestrator_model")), rows))
    return (name, effort), rows


def _orchestrated(by_seat, wrote, checks):
    """Split each model's usage over what it wrote. An unknown release shares in each
    model's usage. Where neither matches, the whole seat's work shares it.  What the seat's final
    checks took (`checks`) is its reviewing, split evenly over all it wrote, whoever checked."""
    for seat, work in wrote.items():
        if seat in checks:
            for (_, reviewer), count in Counter(row for _, rows in work for row in rows).items():
                reviewer.add(checks[seat], Fraction(count, len(work)))
        if seat not in by_seat:
            continue
        for model, used in by_seat[seat].by_model().items():
            matches = [item for item in work if item[0] in (model, None)] or work
            counts = Counter(row for _, rows in matches for row in rows)
            for (row, _), count in counts.items():
                row.add(used, Fraction(count, len(matches)))


def counted(usage=None, seats=None, *, until=None, with_own=False):
    """{"since", "until", "teams", "crews", "sizes", "own_sizes", "first_issues", "rounds",
    "extra_rounds", "usage", "seats"}.  The window, then per team, most tasks first, each role's
    {"name", "effort", "harness", "model"} from its first run, except that the first review of
    the earliest reviewed attempt (including attempts before the first verdict) supplies the
    reviewer's effort and, where it recorded either, both harness and model, and that attempt
    supplies the reviewer's name (and harness and model when the review recorded neither).
    Each crew holds just the names and efforts.  Each team and crew counts its tasks, those
    whose first run merged (`history.merged`), those any of whose runs merged (`live`), those
    whose first review (first written of the lowest positive round of the earliest attempt with
    one) passed in round 1 (`first_pass`) and live tasks with a positive `landing_breaks` on any
    run (`broke`).
    Across all runs, including attempts before the first verdict, it counts reviews with a
    positive round (`reviews`), their non-negative `blocking` summed (`issues`), `findings` rows
    with a text `outcome` (`disputed`) and of those the ones `conceded` or `dropped` (`taken_back`).
    It sums hours (`HOURS`) and `usage` by role (`week_meters.run_usage`) exactly over those same
    runs, including runs still in progress, and adds each task's share of its orchestrator's
    usage (`_orchestrated`).  Each team, crew and row of their `VIEWS` holds beside its `usage`
    what the own changes of the writers of its tasks took (`usage_own`): each writer's, by name
    and effort as recorded, own changes' shares of its seat's usage (`orchestrator`) and their
    runs' usage, divided evenly over the tasks it wrote in the window.  A writer of no task there
    leaves its own changes in no `usage_own`, only in `own_sizes`, and a task with no writer (a
    manual launch) carries none.  Each task's `reviewer` takes its share of its seats' final
    checks too (`_orchestrated`).
    Each team and crew also holds the same of its tasks live (`usage_live`) and its own `VIEWS`
    over its tasks alone: per `SIZE`
    lines, smallest first, the tasks whose size is at most `upto` and over `upto` less SIZE,
    `lines_live` the sizes of those live summed;
    per number of `blocking` issues that first review found, fewest first,
    the tasks whose first review holds a non-negative whole `blocking`, with `first_run` and no
    `lines_live`; per number of rounds a task went through,
    the sum of each attempt's highest round (including attempts before the first verdict),
    fewest first, including zero, and by the most rounds any attempt went past its recorded limit
    (`_rounds`) for tasks given extra rounds. At the top level the views are `summed` over
    every team; per `OWN_SIZE` lines, smallest first, the same of the own changes (`changes`,
    `live`, `lines_live`, `hours`, `usage`), `usage.orchestrator` of the entry of `seats` its
    first run's `own_orchestrator` and `own_orchestrator_effort` name and `usage.reviewer` of
    that seat's final checks (`_share`), each own
    change one share, sized or not; `usage` over every run and final check (`executor`,
    `reviewer`) and seat (`orchestrator`); and `seats`, per orchestrator
    and effort (`sum_seats`), with the own turns, done checks and outcomes of each, those of no
    effort under `_seat`'s: an outcome is the counted tasks whose first run names one plan line
    under one session, owned by its earliest task's orchestrator and effort, live where any of
    its tasks went live.  `seats` is `week_meters.seat_usage`'s `(usage, turns, checks)`.
    `with_own` adds each own team, the seats' work by release and every launch (`_launches`)."""
    until = time.time() if until is None else until
    since = until - WINDOW
    by_turn, usage, turns_of = usage or {}, {}, defaultdict(list)    # {run: [(at, Usage, 1)]}
    for (run_id, role, at), used in by_turn.items():
        usage.setdefault((run_id, role), Usage()).add(used)
        turns_of[run_id].append((at, used, 1))
    changes, launches = {}, []
    for row in history.changes_since(since):
        changes.setdefault(row.get("change") or row["run_id"], []).append(row)
    reviewed, first_reviews, disputes = history._reviews_read()
    # own_teams: as `teams` but with the first review's effort alone (None where never reviewed),
    # and the `outcomes` its tasks touched, {(session, line): (earliest task's orchestrator,
    # lived by any task)}
    teams, crews, own_teams, own_sizes, by_line = {}, {}, {}, {}, {}
    wrote = defaultdict(list)
    # what each writer's own changes took, and for each task it wrote that task's rows to carry
    # it; keyed by the writer, not its seat, as a seat of no effort pools many writers (`_seat`)
    took, carried = defaultdict(_unused), defaultdict(list)
    for change, runs in changes.items():
        # the run a change is named for began it, whatever start a relaunch ties with; a change
        # comes whole, so a task or own change whose first run ended outside the window, or
        # recorded no end, takes its relaunches out with it
        runs.sort(key=lambda row: (row["run_id"] != change, row.get("started_at") or 0,
                                   row["run_id"]))
        own, spent = _judged(runs, "seat PR", since, until)
        if own:
            writer, share = _share(wrote, own[0], "own_orchestrator")
            if writer:
                _add_runs(took[writer], spent, usage, share)
            if with_own:
                first = own[0]
                name, effort = writer or (first.get("orchestrator"), first.get("orchestrator_effort"))
                release = first if name == first.get("orchestrator") else {}
                who = {"name": name, "effort": effort, "harness": release.get("orchestrator_harness"),
                       "model": release.get("orchestrator_model")}
                launches += _launches(own, {"orchestrator": who, "executor": None, "reviewer": None},
                                      share, reviewed, turns_of)
            if (size := _size(own)) is not None:
                _, live = _merged(own)
                count = own_sizes.setdefault(_upto(size, OWN_SIZE),
                                             _bucket(("changes", "live", "lines_live")))
                count["changes"] += 1
                count["live"] += live
                count["lines_live"] += size * live
                _add_work(count, spent, usage, share)
        task, spent = _judged(runs, "task", since, until)
        if not task:
            continue
        by_run = [[row for row in reviewed.get(run["run_id"], ()) if history.numbered_review(row)]
                  for run in spent]
        first = task[0].copy()
        reviewed_run, review = next(
            ((row, first_reviews[row["run_id"]]) for row in spent
             if row["run_id"] in first_reviews), (None, {}))
        if review:
            first["reviewer"] = reviewed_run.get("reviewer")
            first["reviewer_effort"] = review.get("effort")
            harness, model = recorded(review.get("harness")), recorded(review.get("model"))
            if not (harness or model):
                harness, model = (reviewed_run.get("reviewer_harness"),
                                  reviewed_run.get("reviewer_model"))
            first.update(reviewer_harness=harness, reviewer_model=model)
        named = {role: {"name": first.get(role), "effort": first.get(f"{role}_effort")}
                 for role in ROLES}
        roles = {role: {**did, "harness": first.get(f"{role}_harness"),
                        "model": first.get(f"{role}_model")} for role, did in named.items()}
        # a task no attempt of which reached a review has no reviewer effort in `own`, even
        # where runs.reviewer_effort kept the assigned one, so it stays in its builder's row under
        # the reviewer it was assigned without counting as a review at an effort never run; one
        # reviewed at no recorded effort is `reviewed`, so it counts under no marked effort
        own_roles = {**roles, "reviewer": {**roles["reviewer"], "effort": review.get("effort"),
                                           "reviewed": bool(review)}}
        # A name alone cannot identify yesterday's worker model. Keep it distinct from a role
        # nobody was assigned, which can match a team configured without that role.  Reading the
        # model off such a run's turns failed review on 11 Dec 2026 (a launch alias or a helper
        # model can stand where the worker's did), so it is in no row until it leaves the window.
        # Asked on 16 Dec 2026, the owner: "Leave all four".
        for role in USAGE_ROLES:
            did = own_roles[role]
            if did["name"] is not None and not (did["harness"] or did["model"]):
                own_roles[role] = None
        own_key = repr(own_roles)
        # a task counts in its team, in its crew of names and efforts alone, and in its own team
        both = [teams.setdefault(repr(roles), _team(roles)),
                crews.setdefault(repr(named), _team(named)),
                own_teams.setdefault(own_key, {**_team(own_roles), "outcomes": {}})]
        first_merged, live = _merged(task)
        broke = live and any(map(history.broke_at_landing, task))
        size = _size(task)
        upto = None if size is None else _upto(size, SIZE)
        issues = review.get("blocking")
        went, extra = _rounds(spent, by_run)
        writer, share = _share(wrote, first, "orchestrator")
        if with_own:
            launches += _launches(task, own_roles, share, reviewed, turns_of)
        owed = []
        if writer:
            carried[writer].append(owed)
        for team in both:
            team["first_run"] += first_merged
            team["first_pass"] += review.get("round") == 1 and review.get("verdict") == "PASS"
            team["broke"] += broke
            # all under the first review's model, a later reviewer's own too: those were 185 of
            # 18,349 issues over 30 days to 17 Dec 2026, and a task stands in one row a role
            team["reviews"] += sum(map(len, by_run))
            team["issues"] += sum(row["blocking"] for rows in by_run for row in rows
                                  if _whole(row.get("blocking")))
            for row in spent:
                disputed, taken_back = disputes.get(row["run_id"], (0, 0))
                team["disputed"] += disputed
                team["taken_back"] += taken_back
            if live:
                _add_runs(team["usage_live"], spent, usage, share)
            counts = [team]
            if upto is not None:
                counts.append(team["sizes"].setdefault(upto, _tasks(VIEWS[0][2])))
                counts[-1]["lines_live"] += size * live
            for (view, _, fields), bucket in zip(VIEWS[1:], (issues, went, extra)):
                if _whole(bucket):
                    counts.append(team[view].setdefault(bucket, _tasks(fields)))
                    counts[-1]["first_run"] += first_merged
            for count in counts:
                count["tasks"] += 1
                count["live"] += live
                _add_work(count, spent, usage, share)
                owed.append(count["usage_own"])
        # grouped by the recorded `runs.session`, never live rename pointers
        # (`config.resolve_session`): `orch.forget_seat` drops those pointers and a reused name
        # re-points them, so reading live state would change historical 30-day counts
        if (session := recorded(first.get("session"))) and (line := recorded(first.get("plan_line"))):
            started = first.get("started_at")
            at = (started if isinstance(started, (int, float)) and not isinstance(started, bool)
                  else first["finished_at"], first["finished_at"], first["run_id"])
            seat = _seat(**named["orchestrator"])
            if (outcome := by_line.get((session, line))) is None:
                by_line[session, line] = [at, seat, live, roles["orchestrator"], {own_key}]
            else:
                if at < outcome[0]:
                    outcome[0], outcome[1], outcome[3] = at, seat, roles["orchestrator"]
                outcome[2] = outcome[2] or live
                outcome[4].add(own_key)
    by_seat, turns, checks = seats or ({}, (), ())
    checked = {key[:2]: used for key, used in by_seat.items() if len(key) > 2}
    by_seat = {key: used for key, used in by_seat.items() if len(key) == 2}
    _orchestrated(by_seat, wrote, checked)
    for writer, tasks in carried.items():
        for row in (row for owed in tasks for row in owed):
            for role, used in took[writer].items():
                row[role].add(used, Fraction(1, len(tasks)))
    for team in (*teams.values(), *crews.values(), *own_teams.values()):
        for view, key, _ in VIEWS:
            team[view] = [{key: bucket, **count} for bucket, count in sorted(team[view].items())]
    work, by_release = {}, {}   # each seat's turn seconds and check gaps, together and by release
    for at, found in enumerate((turns, checks)):
        for name, effort, harness, model, value in found:
            seat = _seat(name, effort)
            work.setdefault(seat, ([], []))[at].append(value)
            if with_own:
                by_release.setdefault((*seat, harness, model), ([], []))[at].append(value)
    outcomes = {}   # {seat: [outcomes, outcomes_live]}
    for key, (_, seat, lived, owner, seen) in by_line.items():
        tried = outcomes.setdefault(seat, [0, 0])
        tried[0] += 1
        tried[1] += lived
        for own_key in seen:
            own_teams[own_key]["outcomes"][key] = (owner, lived)
    seat_rows, orch_usage = sum_seats(by_seat, work, outcomes)
    window = sum_usage(usage)
    for used in checked.values():
        window["reviewer"].add(used)
    team_rows = sorted(teams.values(), key=lambda team: -team["tasks"])
    result = {"since": since, "until": until,
              "teams": team_rows,
              "crews": sorted(crews.values(), key=lambda crew: -crew["tasks"]),
              **summed(team_rows),
              "own_sizes": [{"upto": upto, **count} for upto, count in sorted(own_sizes.items())],
              "usage": {**window, "orchestrator": orch_usage},
              "seats": seat_rows}
    if with_own:
        return (result, sorted(own_teams.values(), key=lambda team: -team["tasks"]), by_release,
                launches)
    return result
