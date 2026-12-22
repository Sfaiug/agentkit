"""`ak models` and the own-run summaries behind it and the `your runs` screen (`menu.py`).

`ak models` prints each role's models by the tasks they did with the team now (`own.py`);
`--json` prints ak's own run counts (`live`), task counts (`runs`), role tables (`own`),
plan week meters (`week_meters`) and plan prices (`money`), asking nothing over the network
and ranking no model.
"""

from collections import Counter, defaultdict
import decimal
import fractions
import json
import sys
import time

from . import command_help, config, rates, record, role_choices, terminal

EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def effort_rank(effort):
    """Where an effort stands among the words ak knows, the highest last; a word ak does not
    know, or no effort, stands below them all."""
    return EFFORT_ORDER.index(effort) if effort in EFFORT_ORDER else -1


# the roles `live` reports per configured model and effort, and the run column holding each role's
# effort (None where it was not recorded); a review's effort is its review row's
ROLES = ("orchestrate", "execute", "review")
EFFORT_OF = {"orchestrate": "own_orchestrator_effort", "execute": "executor_effort"}


def live(cfg, now=None):
    """ak's own numbers per configured model, the effort it ran at and role, which never rank.
    Off the history's runs that ended with a verdict of the work (`record.JUDGED`): of the runs
    it executed, how many and the share merged in round 1 (`history.merged`); of the pull
    requests its seat wrote (the row's `own_orchestrator`), how many and the share merged in
    round 1.  Of the runs it finished a review of, by its harness and model id, whatever became
    of them since, how many and the share it let through in round 1 (`history.reviewed_runs`).
    {(name, effort): {role: {"runs", "round_1"} or None}}: a key per effort the model's runs
    recorded, the strongest first, effort None for runs that recorded none and for a model that
    ran nothing."""
    from . import history
    now = time.time() if now is None else now
    rows = [row for row in history.ended_runs(0, now) if row.get("final_state") in record.JUDGED]
    first = {row["run_id"] for row in rows
             if (row.get("rounds_used") or 0) <= 1 and history.merged(row)}
    found = {}
    for name in config.offered(cfg):
        counts = {}     # {effort: {role: (runs, of them in round 1)}}
        for role, column in (("orchestrate", "own_orchestrator"), ("execute", "executor")):
            for row in rows:
                if row.get(column) == name:
                    mine = counts.setdefault(row.get(EFFORT_OF[role]) or None, {})
                    runs, in_first = mine.get(role, (0, 0))
                    mine[role] = (runs + 1, in_first + (row["run_id"] in first))
        entry = cfg["models"][name]
        for effort, reviewed in history.reviewed_runs(entry["harness"], entry["model"]).items():
            counts.setdefault(effort or None, {})["review"] = reviewed
        for effort in sorted(counts, key=lambda word: (word is None, -effort_rank(word))) or [None]:
            found[name, effort] = {
                role: share(*counts.get(effort, {}).get(role, (0, 0))) for role in ROLES}
    return found


def share(runs, in_round_1):
    """`{"runs", "round_1"}`: how many runs, and the share of them in round 1; None with none."""
    return {"runs": runs, "round_1": round(100 * in_round_1 / runs)} if runs else None


def team_now(cfg, record):
    """Each role's marked models and efforts in order, keyed as history counts them.
    A blank legacy effort keeps its row at None without drawing it in use."""
    from . import ledger, own
    # A moved seat can outlive the model it would go back to.
    if record.get("back_to") and record["back_to"] not in config.offered(cfg):
        record = {**record, "back_to": None}
    team = {role: {} for role in ledger.ROLES}
    for role, marks in team.items():
        for name, efforts in role_choices.marked(cfg, record, role).items():
            model = own.model_of({"name": name}, cfg)
            for word in efforts:
                effort = ledger.recorded(word)
                marks[(*model, effort)] = effort is not None
    return team


def _printed(value):
    """Exact Fraction `value` rounded once to six significant digits as a Decimal, as a float holds
    none below its own smallest, and one past a float's largest in magnitude as that largest."""
    if value > sys.float_info.max:
        return sys.float_info.max
    if value < -sys.float_info.max:
        return -sys.float_info.max
    return decimal.Context(prec=6).divide(value.numerator, value.denominator)


def by_plan(days, fits=None):
    """`ak models --json`'s `week_meters`: `week_meters.days` summed by plan, the points to six
    significant digits, the fitted rates and share counted kept exact until `dumped` rounds them."""
    fits, plans = rates.fitted(days) if fits is None else fits, {}
    for provider, plan, points, tokens in days:
        summed = plans.setdefault(provider, {}).setdefault(plan, [0, defaultdict(Counter)])
        summed[0] += points
        for model, counts in tokens.items():
            summed[1][model].update(counts)
    return {provider: {plan: {"points": float(f"{float(points):.6g}"), "tokens": tokens,
                              "rates": fits[provider, plan],
                              "counted": rates.counted(points, tokens, fits[provider, plan])}
                       for plan, (points, tokens) in found.items()}
            for provider, found in plans.items()}


def dumped(value, at="\n"):
    """`value` as JSON, as `json.dumps(value, indent=2, allow_nan=False)` writes it but each
    Decimal as its digits and each Fraction rounded once to six significant digits (`_printed`),
    which json writes of neither; `at` begins each of its lines but the first."""
    inner = at + "  "
    if isinstance(value, rates.Usage):
        value = value.as_json()
    if isinstance(value, fractions.Fraction):
        value = _printed(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, dict) and value:
        return "{" + ",".join(
            f"{inner}{json.dumps(key if isinstance(key, str) else json.dumps(key))}: "
            f"{dumped(item, inner)}" for key, item in value.items()) + at + "}"
    if isinstance(value, (list, tuple)) and value:
        return "[" + ",".join(inner + dumped(item, inner) for item in value) + at + "]"
    return json.dumps(value, allow_nan=False)


def plans(cfg, until=None):
    """{(provider, plan): share counted} over the ledger's window, in order of first use: 0 where
    a meter rose and no fitted rate counts any of it, None where none rose.  A provider whose
    readings and logins name no plan has no entry, there being none to hold its rise against."""
    from . import ledger, week_meters
    until = time.time() if until is None else until
    days = week_meters.days(cfg, until - ledger.WINDOW, until)
    meters = by_plan(days)
    found = {(provider, plan): meters[provider][plan] for provider, plan, _, _ in days}
    return {key: 0 if plan["counted"] is None and plan["points"] > 0 else plan["counted"]
            for key, plan in found.items()}


def counted(cfg, until=None, *, with_own=False):
    """`(runs, plans, paid)` (plus `own_teams` and the seats' `worked` when `with_own`) over the
    ledger's window ending at `until` (now): the shared week meters read once, models' rates
    fitted from them, runs' and seats' usage valued at those rates, the ledger counted with both
    (`ledger.counted`), the plans summed (`by_plan`), and each plan's monthly price
    (`money.month`)."""
    from . import ledger, money, week_meters
    until = time.time() if until is None else until
    since = until - ledger.WINDOW
    meters = week_meters.shared_weeks(cfg, since, until)
    days = week_meters.days(cfg, since, until, meters=meters)
    fits = rates.fitted(days)
    plans = by_plan(days, fits)
    # Usage is read inside the window alone, so a counted task's attempts from before it keep
    # their hours and not their tokens (under half a percent of a window's tokens when asked),
    # as a turn whose tokens reached only its run's total has none.  Asked on 16 Dec 2026
    # whether to count them, the owner: "Leave all four".
    by_run = week_meters.run_usage(cfg, since, until, fits, meters=meters)
    seats = week_meters.seat_usage(cfg, since, until, fits, meters=meters)
    got = ledger.counted(by_run, seats, until=until, with_own=with_own)
    paid = money.month(cfg, plans)
    return (got[0], plans, paid, *got[1:]) if with_own else (got, plans, paid)


def main(argv):
    if command_help.show("models", argv):
        return 0
    flags = set(argv)
    if flags - {"--json"}:
        raise config.Error(f"usage: ak models [--json]  (got {argv!r})")
    cfg = config.load()
    seat = config.active_session(cfg) or cfg["defaults"]     # the seat it runs in, else new seats
    from . import menu, own
    now, marked = menu.team_over(cfg, seat)
    runs, plans, paid, own_teams, worked = counted(cfg, with_own=True)
    as_json = "--json" in flags
    mine = own.by_role(own_teams, marked, worked, cfg, now, all_rows=as_json)
    if not as_json:
        print("\n".join(own.lines(mine, cfg, terminal.layout_width(), paid)[0]))
        return 0
    sys.stdout.write(dumped({
        # `name @ effort`, the name alone for no effort, a name's own @ doubled so that a
        # model named `acme @ max` never takes the key of acme's runs at max
        "live": {name.replace("@", "@@") + (f" @ {effort}" if effort else ""): roles
                 for (name, effort), roles in live(cfg).items()},
        "runs": runs, "own": mine, "week_meters": plans, "money": paid}))
    print()
    return 0
