"""`ak models` and the own-run summaries behind it and the `your runs` screen (`menu.py`).

`ak models` prints each role's models by the tasks they did with the team now (`own.py`);
`--json` prints ak's own run counts (`live`), task counts (`runs`), role tables (`own`),
plan week meters (`week_meters`), plan prices (`money`), and per-role task usage (`task_usage`),
asking nothing over the network and ranking no model.  Also holds the name-matching and float
helpers `spend.py` still uses while token prices remain.
"""

import decimal
import fractions
import json
import math
import re
import sys
import time

from . import command_help, config, rates, record, terminal
from .boards import effort_rank


def normal(text):
    """A model's name as every board and config spells it alike: its letters and digits."""
    return re.sub(r"[^a-z0-9]", "", text.rsplit("/", 1)[-1].lower())


def found(index, model):
    """A stored board's rows for one model: under its exact name, else under a board's name naming
    no version of its own that `model` extends with one (`Acme Pro` for `acme-pro-1.0`, never
    `Acme 5` for `acme-5-5`), else under the one board name that is `model` with a qualifier in
    brackets (`Acme 5 (Default Fallback)`; two such names stand for nothing), else under each
    board name that adds a version or date to a `model` naming none (`Acme Flash 1017` for
    `acme-flash`), else the same matches without a trailing `-free` pricing tier; none where the
    board has nothing for it or `model` holds no letter or digit, which names nothing
    (`catalog._names`)."""
    wanted = normal(model)
    if not wanted:
        return []
    if wanted in index:
        return index[wanted]
    stems = [stem for stem in index if stem and not stem[-1].isdigit()
             and wanted.startswith(stem) and wanted[len(stem):].isdigit()]
    if stems:
        return index[max(stems, key=len)]
    qualified = [stem for stem, hits in index.items()
                 if normal(re.sub(r"\([^()]*\)", "", hits[0]["model"])) == wanted]
    if len(qualified) == 1:
        return index[qualified[0]]
    extended = [hit for stem, hits in index.items() for hit in hits
                if not wanted[-1:].isdigit() and stem.startswith(wanted)
                and stem[len(wanted):].isdigit()]
    if extended:
        return extended
    if model.endswith("-free"):
        # Free is a pricing tier, so use the underlying model's board rows.
        return found(index, model.removesuffix("-free"))
    return []


def _release_index(releases):
    index = {}
    for release in releases:
        # the name first: `found` reads the first hit's for a bracketed qualifier; either may lack
        for name in filter(None, (release["name"], release["slug"])):
            index.setdefault(normal(name), []).append({"model": name, "release": release})
    return index


def _task_usage(cfg):
    from . import spend     # here, not at the top: spend reads this module as it loads
    return spend.roles(cfg)


def _to_float(value):
    """Exact rational or numeric `value` as a finite float, else None."""
    if value is None:
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if math.isfinite(out) else None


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
    from . import history     # here, not at the top: spend reads this module without the database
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
    """{role (ledger.ROLES): {(harness, model, effort): whether drawn in use}}: the models seat
    `record`, or [defaults], holds for each role in the order held, each the model its name runs
    (`own.model_of`) at the effort a run launched now records (`config.run_marks`), None for none
    (`config.launched_effort`), drawn in use (own.by_role) where it records one."""
    from . import own       # here, not at the top: spend reads this module without the database
    marks = config.run_marks(cfg, record)
    return {role: {(*own.model_of({"name": name}, cfg), effort): effort is not None
                   for name in names
                   for effort in [config.launched_effort(marks, name, role)]}
            for role, names in (("orchestrator", [record["orchestrator"]]),
                                ("executor", record["workers"]),
                                ("reviewer", record.get("reviewers", record["workers"])))}


def _printed(value):
    """Exact Fraction `value` rounded once to six significant digits as a Decimal, as a float holds
    none below its own smallest, and one past a float's largest in magnitude as that largest."""
    if value > sys.float_info.max:
        return sys.float_info.max
    if value < -sys.float_info.max:
        return -sys.float_info.max
    return decimal.Context(prec=6).divide(value.numerator, value.denominator)


def by_plan(days, fits=None):
    """`ak models --json`'s `week_meters`, {provider: {plan: {"points", "tokens", "rates"}}}:
    `days`, `week_meters.days`'s, summed by plan, the points to six significant digits, and the
    rates fitted from them (`rates.fitted`), each rounded once from the fit's exact value to six
    significant digits (`_printed`)."""
    fits, plans = rates.fitted(days) if fits is None else fits, {}
    for provider, plan, points, tokens in days:
        summed = plans.setdefault(provider, {}).setdefault(plan, [0, {}])
        summed[0] += points
        for model, count in tokens.items():
            summed[1][model] = summed[1].get(model, 0) + count
    return {provider: {plan: {"points": float(f"{float(points):.6g}"), "tokens": tokens,
                              "rates": {model: _printed(rate)
                                        for model, rate in fits[provider, plan].items()}}
                       for plan, (points, tokens) in found.items()}
            for provider, found in plans.items()}


def dumped(value, at="\n"):
    """`value` as JSON, as `json.dumps(value, indent=2, allow_nan=False)` writes it but each
    Decimal as its digits and each Fraction rounded once to six significant digits (`_printed`),
    which json writes of neither; `at` begins each of its lines but the first."""
    inner = at + "  "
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
    """[(provider, plan)] `counted`'s `money.month` names over the ledger's window ending at
    `until` (now), without fitting rates or counting the runs."""
    from . import ledger, week_meters
    until = time.time() if until is None else until
    return week_meters.plans(cfg, until - ledger.WINDOW, until)


def counted(cfg, until=None, *, with_own=False):
    """`(runs, plans, paid)` (plus `own_teams` and the seats' `worked` when `with_own`) over the
    ledger's window ending at `until` (now): the shared week meters read once, models' rates
    fitted from them, runs' and seats' usage valued at those rates, the ledger counted with both
    (`ledger.counted`), the plans summed (`by_plan`), and each plan's monthly price
    (`money.month`)."""
    # here, not at the top: spend reads this module without the database
    from . import ledger, money, week_meters
    until = time.time() if until is None else until
    since = until - ledger.WINDOW
    meters = week_meters.shared_weeks(cfg, since, until)
    days = week_meters.days(cfg, since, until, meters=meters)
    fits = rates.fitted(days)
    plans = by_plan(days, fits)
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
    from . import own       # here, not at the top: spend reads this module without the database
    runs, plans, paid, own_teams, worked = counted(cfg, with_own=True)
    mine = own.by_role(own_teams, team_now(cfg, seat), worked, cfg)
    if "--json" not in flags:
        print("\n".join(own.lines(mine, cfg, terminal.layout_width(), paid)[0]))
        return 0
    _, shares = _task_usage(cfg)
    sys.stdout.write(dumped({
        # `name @ effort`, the name alone for no effort, a name's own @ doubled so that a
        # model named `acme @ max` never takes the key of acme's runs at max
        "live": {name.replace("@", "@@") + (f" @ {effort}" if effort else ""): roles
                 for (name, effort), roles in live(cfg).items()},
        "task_usage": {name: {effort: {role: share for role, (share, *_) in did.items()}
                              for effort, did in efforts.items()}
                       for name, efforts in shares.items()},
        "runs": runs, "own": mine, "week_meters": plans, "money": paid}))
    print()
    return 0
