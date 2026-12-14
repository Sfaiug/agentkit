"""What each plan's weekly meters rose, and the tokens that ran meanwhile, a day at a time (`days`),
and what each run's builds and reviews (`run_usage`) and each orchestrator's seats (`seat_usage`)
took of them: it hides how readings and tokens are paired.  A step is two probe readings of a
login's shared week next to each other in time, holding the tokens the login ran on its provider's
harnesses after the first and by the second, so nothing between two readings is kept, cut or
carried.  A token costs no price here: a meter is what a plan gives.  `ak models --json` sums the
days into `week_meters`, fits each model's rates from them, and values every run's and seat's
turns at those rates.
"""

from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from fractions import Fraction
import functools
from pathlib import Path
import sqlite3

from . import config, history, rates, staffing, usage

DAY = 86400
WEEK = 7 * DAY


def days(cfg, since, until, *, meters=None):
    """[(provider, plan, points, {model: {"output": count, "other": count}})] for each login,
    plan and UTC day with a step that counts between `since` and `until`.  A step belongs to the
    day of its second reading.  Its points are summed exactly, so that days summed and rounded
    once are what `math.fsum` makes of their steps.

    A login's readings are its countable readings (`_countable`) of its shared week
    (`shared_weeks`), in the order of `at`, then of the row; any other row is no reading.  A step
    is two of a login's readings next to each other: it counts where both name one plan
    (`usage._text`) and the second holds no less than the first, rising by the difference, as a
    step across two plans, from or to a reading naming none, or down (a week that began again)
    says nothing of what its tokens took.  It holds the login's
    rows of its provider's harnesses (`_ours`) after its first reading and by its second:
    a seat row its `tokens`, a turn row its four counts summed, each a whole number or a turn
    row's NULL, summing above zero.  Output counts apart from the rest, zero where the row
    kept none.  A step holding a row of no model counts for nothing, as what that row ran is
    unknown.  Read in one transaction of the history, so a row written meanwhile is in all
    reads or none.  A history that cannot answer, such as one whose readings keep no plan,
    gives no days."""
    return _days(cfg, since, until, meters=meters)


def plans(cfg, since, until):
    """[(provider, plan)] `days` names over `[since, until]`, once each in its order: what
    `ak models --json` reads for `money.month`, read-only (never migrating or waiting on a
    history writer) and reading only token rows with no model (the only ones that can drop a
    step), so a page opening on a home with months of runs stays fast."""
    return list(dict.fromkeys((provider, plan) for provider, plan, _, _
                              in _days(cfg, since, until, unnamed_only=True)))


def _days(cfg, since, until, *, meters=None, unnamed_only=False):
    ours = _ours(cfg)
    if not unnamed_only:
        history._ensure_migrated()      # a meter_readings table from before plan and scope has neither
    unnamed = " AND (typeof(model) != 'text' OR model = '')" if unnamed_only else ""
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")     # one snapshot for the reads; in WAL no write waits
            active = shared_weeks(cfg, since, until, db=db) if meters is None else meters
            logins = _readings(db, active, since, until)
            if not logins:
                return []
            # seat_tokens creates `seat_usage` separately, and read-only `plans` skips creating an
            # absent `turn_usage`: either table missing means no rows of its kind yet
            output = _optional(db, "seat_usage", "output")
            seats = (db.execute(f"SELECT account, event, model, at, tokens, {output} FROM seat_usage "
                                f"WHERE at > ? AND at <= ?{unnamed}", (since, until)).fetchall()
                     if db.execute("SELECT 1 FROM pragma_table_info('seat_usage')").fetchone()
                     else [])
            turns = (db.execute("SELECT account, turn, model, at, input, cache_write, cache_read, "
                                f"output FROM turn_usage WHERE at > ? AND at <= ?{unnamed}",
                                (since, until)).fetchall()
                     if db.execute("SELECT 1 FROM pragma_table_info('turn_usage')").fetchone()
                     else [])
    except (OSError, sqlite3.Error):
        return []
    # {(provider, account): [(at, model, tokens)]}: a row of no one provider's harness is under
    # provider None, no login's, so in no step
    ran = {}
    for account, event, model, at, tokens, output in seats:
        if (found := _seat(ours, event, tokens, output)) is not None:
            provider, tokens = found
            ran.setdefault((provider, account), []).append((at, usage._text(model), tokens))
    for account, turn, model, at, *counts in turns:
        if (found := _turn(ours, turn, counts)) is not None:
            provider, tokens = found
            ran.setdefault((provider, account), []).append((at, usage._text(model), tokens))
    found = {}      # {(provider, account, plan, day): [points, {model: tokens}]}
    for login, readings in logins.items():
        kept = sorted(ran.get(login, []), key=lambda row: row[0])
        times = [at for at, *_ in kept]
        for (began, low, plan), (at, used, then) in zip(readings, readings[1:]):
            step = kept[bisect_right(times, began):bisect_right(times, at)]
            if (plan is None or plan != then or used < low
                    or any(model is None for _, model, _ in step)):
                continue
            day = found.setdefault((*login, plan, int(at // DAY)),
                                   [Fraction(0), defaultdict(Counter)])
            day[0] += Fraction(used - low)
            for _, model, counts in step:
                day[1][model].update(counts)
    return [(provider, plan, points, tokens)
            for (provider, _, plan, _), (points, tokens) in found.items()]


def run_usage(cfg, since, until, fitted, *, meters=None):
    """{(run_id, role): rates.Usage} of the `turn_usage` rows in
    (since, until] naming a run and a role, valued at `fitted`, `rates.fitted`'s exact rates.

    A row with tokens to count (`_turn`) is valued under its login's plan at its time
    (`_valued`).  {} where the history cannot answer."""
    ours = _ours(cfg)
    history._ensure_migrated()      # a meter_readings table from before plan and scope has neither
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")
            active = shared_weeks(cfg, since, until, db=db) if meters is None else meters
            logins = _readings(db, active, since, until)
            turns = db.execute(
                "SELECT run_id, role, account, turn, model, at, input, cache_write, cache_read, "
                "output FROM turn_usage WHERE at > ? AND at <= ?", (since, until)).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    rows = []
    for run_id, role, account, turn, model, at, *counts in turns:
        run_id, role = usage._text(run_id), usage._text(role)
        if run_id is not None and role is not None and (found := _turn(ours, turn, counts)) is not None:
            rows.append(((run_id, role), found[0], account, model, at, found[1]))
    return _valued(logins, fitted, rows)


def seat_usage(cfg, since, until, fitted, *, meters=None):
    """`(by_seat, turns, checks)` of the seats in (since, until], from one snapshot, so a turn
    and the usage a tick kept with it count together: `by_seat`, {(orchestrator, effort):
    rates.Usage} of the `seat_usage` rows, valued at `fitted`,
    `rates.fitted`'s exact rates; each `seat_turns` row's `(orchestrator, effort, harness, model,
    seconds)` whose seconds are a number, harness and model its `seat_turn_models` row's; and
    each `done_checks` row's `(model, effort, orchestrator_harness, orchestrator_model, gaps)`.

    A usage row with tokens to count (`_seat`) is valued under its login's plan at its time
    (`_valued`), keyed by its `orchestrator` and `effort` (each text or None).  None of a table
    the history does not hold or cannot read, and none of any where it cannot answer."""
    ours = _ours(cfg)
    history._ensure_migrated()      # a meter_readings table from before plan and scope has neither
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")
            active = shared_weeks(cfg, since, until, db=db) if meters is None else meters
            logins = _readings(db, active, since, until)
            seat = _optional(db, "seat_usage", "orchestrator", "effort", "output")
            release = _optional(db, "done_checks", "orchestrator_harness", "orchestrator_model")
            # a history no tick has made `seat_turn_models` in yet names no turn's harness or model
            models = ("seat_turn_models" if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'seat_turn_models'").fetchone()
                else "(SELECT NULL AS event, NULL AS harness, NULL AS model)")
            seats, turns, checks = (_readable(db, query, since, until) for query in (
                f"SELECT {seat}, account, event, model, at, tokens "
                "FROM seat_usage WHERE at > ? AND at <= ?",
                "SELECT orchestrator, effort, harness, model, seconds FROM seat_turns "
                f"LEFT JOIN {models} USING (event) "
                "WHERE at > ? AND at <= ? AND typeof(seconds) IN ('integer', 'real')",
                f"SELECT model, effort, {release}, gaps FROM done_checks WHERE at > ? AND at <= ?"))
    except (OSError, sqlite3.Error):
        return {}, [], []
    rows = []
    for orchestrator, effort, output, account, event, model, at, tokens in seats:
        if (found := _seat(ours, event, tokens, output)) is not None:
            rows.append(((orchestrator if isinstance(orchestrator, str) else None,
                          effort if isinstance(effort, str) else None),
                         found[0], account, model, at, found[1]))
    return _valued(logins, fitted, rows), turns, checks


def _optional(db, table, *fields):
    """Select NULL for each column an older read-only history lacks."""
    columns = {name for name, in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
    return ", ".join(field if field in columns else "NULL" for field in fields)


def _readable(db, query, since, until):
    """`query`'s rows over (since, until], none where its table is not there yet (seat_tokens
    makes `seat_usage` and `seat_turns` at its first read) or cannot be read: one table never
    takes another's rows with it."""
    try:
        return db.execute(query, (since, until)).fetchall()
    except sqlite3.Error:
        return []


def _valued(logins, fitted, rows):
    """{key: rates.Usage} of `(key, provider, account, model, at,
    tokens)` rows: each row's plan is the one its login's reading (`logins`) last at or before
    `at` names, else its first reading after; where that names a plan with rates in `fitted`
    for its model, each kind takes `tokens * rate / MILLION` points under `(provider, plan,
    model)`, summed exactly (a plan taking none not named), else, as for a row of provider None,
    its tokens are `unrated`."""
    times = {login: [at for at, *_ in readings] for login, readings in logins.items()}
    used = defaultdict(rates.Usage)
    for key, provider, account, model, at, tokens in rows:
        readings = logins.get((provider, account))
        plan = (readings[max(0, bisect_right(times[provider, account], at) - 1)][2]
                if readings else None)
        model = usage._text(model)
        by_kind = fitted.get((provider, plan), {}).get(model)
        entry = used[key]
        if by_kind is None:
            entry.unrated[model] += sum(tokens.values())
        elif points := sum(count * by_kind[kind] for kind, count in tokens.items()):
            entry.points[provider, plan, model] += points / rates.MILLION
    return used


def shared_weeks(cfg, since, until, *, db=None, newest=None):
    """{(provider, account): (meter, window)} of each configured provider's logins' shared week,
    read once so `days`, `run_usage` and `seat_usage` select the same readings.  A login's week is
    the one the snapshot of usage names for it now (`usage.week_names`), whatever its window
    (None); a login it names none for, configured or not, as one whose usage cannot be read now,
    takes the one meter no model's own cap (`usage._own_cap`) whose every countable reading
    (`_countable`) in [since, until] spans a week, of that window alone (`WEEK`), and none where
    its readings hold two or none.  `newest`, a (provider, account, meter) of a login's reading
    newer than the snapshot of usage, stands in for what that holds of the login."""
    configured = {name: set(config.accounts(cfg, name) or [config.DEFAULT_ACCOUNT])
                  for name in cfg["providers"]}
    held = {name: prov for name, prov in staffing._cached_providers().items()
            if name in configured}
    weeks = {(provider, login): (meter, None)
             for provider, accounts in usage.week_names(cfg, held).items()
             for account, meter in accounts.items()
             if usage._text(meter) is not None
             and (login := account or config.DEFAULT_ACCOUNT) in configured[provider]}
    if newest and newest[0] in configured:      # a provider config.toml has since dropped has none
        weeks[newest[:2]] = (newest[2], None)
    found = {}
    for provider, account, meter in _week_long(db, since, until):
        if (provider in configured and (provider, account) not in weeks
                and usage._text(account) is not None and usage._text(meter) is not None
                and not usage._own_cap(cfg, provider, {"name": meter})):
            found.setdefault((provider, account), []).append(meter)
    return {**weeks, **{login: (meters[0], WEEK) for login, meters in found.items()
                        if len(meters) == 1}}


def of_week(week, meter, spans):
    """Whether a reading of `meter` spanning `spans` seconds is one of `week`, a login's
    (meter, window) in `shared_weeks`: of any span where its window is None."""
    return week is not None and meter == week[0] and week[1] in (None, spans)


def _week_long(db, since, until):
    """[(provider, account, meter)] of each meter whose every countable reading in [since, until]
    spans a week, read off `db` or a fresh read-only connection; [] where the history cannot be
    read."""
    if db is None:
        try:
            with closing(history._connect(readonly=True)) as db:
                return _week_long(db, since, until)
        except (OSError, sqlite3.Error):
            return []
    return db.execute(f"SELECT provider, account, meter FROM meter_readings WHERE {_countable(db)} "
                      "GROUP BY provider, account, meter HAVING MIN(window_secs IS ?)",
                      (since, until, WEEK)).fetchall()


def _countable(db):
    """Where a `meter_readings` row is a countable reading in [?, ?]: a probe's, of no model's
    own cap of its name (`scope`, which a history from before it lacks), its `used` a number from
    0 to 100 and its `at` a number."""
    return (f"source = 'probe' AND {_optional(db, 'meter_readings', 'scope')} IS NULL "
            "AND typeof(used) IN ('integer', 'real') AND used >= 0 AND used <= 100 "
            "AND typeof(at) IN ('integer', 'real') AND at >= ? AND at <= ?")


def _ours(cfg):
    """{provider: harness match} of every configured provider: whether a harness runs models of
    that provider alone (`config.harness_providers`), so that what ran on it is the provider's."""
    def match(provider):
        return functools.cache(lambda harness: config.harness_providers(cfg, harness) == [provider])
    return {provider: match(provider) for provider in cfg["providers"]}


def _receipt(turn, name):
    """A turn directory's receipt `name` as `worker` wrote it, None once it is gone."""
    try:
        return (Path(turn) / name).read_text().strip()
    except OSError:
        return None


@functools.cache
def _harness(turn):
    """The `harness` receipt of a turn that kept a `turn_usage` row, read once in a process: a row
    is written once its turn has ended, and the receipt changes no more after that."""
    return _receipt(turn, "harness")


def _readings(db, meters, since, until):
    """{(provider, account): [(at, used, plan)] in order} of each login's countable readings
    (`_countable`) of its shared week in [since, until] (`meters`, `of_week`)."""
    rows = db.execute(
        "SELECT provider, account, meter, window_secs, at, used, plan FROM meter_readings "
        f"WHERE {_countable(db)} ORDER BY at, rowid", (since, until)).fetchall()
    logins = {}
    for provider, account, meter, spans, at, used, plan in rows:
        if of_week(meters.get((provider, account)), meter, spans):
            logins.setdefault((provider, account), []).append((at, used, usage._text(plan)))
    return logins


def _seat(ours, event, tokens, output):
    """(provider, tokens) of a `seat_usage` row whose `tokens` is a whole number above zero, None
    for any other: the provider of its event's harness (`_tokens`)."""
    if type(tokens) is not int or tokens <= 0:
        return None
    ran_on = event.split(":", 1)[0] if isinstance(event, str) else None
    return _tokens(ours, ran_on, tokens, output)


def _turn(ours, turn, counts):
    """(provider, tokens) of a `turn_usage` row whose four counts are whole numbers (or NULL)
    summing above zero, None for any other: the provider of its `harness` receipt (`_tokens`),
    None where that is gone or unreadable."""
    if not all(count is None or type(count) is int for count in counts):
        return None
    tokens = sum(count or 0 for count in counts)
    if tokens <= 0:
        return None
    try:
        ran_on = _harness(turn) if isinstance(turn, str) else None
    except ValueError:      # bytes no text decodes, or a NUL in its name
        ran_on = None
    return _tokens(ours, ran_on, tokens, counts[-1])


def _tokens(ours, ran_on, tokens, output):
    """(provider, tokens): the configured provider that alone runs harness `ran_on`, else None,
    and the recorded total split, all of it other when no output count is usable."""
    provider = next((name for name, match in ours.items() if match(ran_on)), None)
    if type(output) is not int or not 0 <= output <= tokens:
        output = 0
    return provider, {"output": output, "other": tokens - output}
