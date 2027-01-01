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

HOUR = 3600
DAY = 86400
WEEK = 7 * DAY
RESET_SHIFT = 2 * HOUR  # resets_at drift past this marks a new week, or a late echo before it
RESET_DROP = 5          # a fall past this under the week's high is a reset seen before resets_at moves


def days(cfg, since, until, *, meters=None):
    """[(provider, plan, day, points, {model: {"input", "cache_write", "cache_read", "output"}})]
    for each login, plan and UTC day (counted from the epoch) with a step that counts between
    `since` and `until`.  A step belongs to the day of its second reading.  Its points are summed
    exactly, so that days summed and rounded once are what `math.fsum` makes of their steps.

    A login's readings are its kept countable readings of its shared week (`_readings`), in the
    order of `at`, then of the row; any other row, and any late echo of an earlier week, is no
    reading at all.  A step is two of a login's readings next to each other: it counts where
    both are in one week and name one plan (`usage._text`), rising by what its second reading
    passes the week's highest reading before it, or 0 where it does not pass it (still keeping
    its tokens on its day).  A step into a new week, across two plans, or from or to a reading
    naming none counts neither points nor tokens.  A step that counts holds the login's rows of
    its provider's harnesses (`_ours`) after its first reading and by its second: a seat row its
    `tokens`, a turn row its four counts summed, each a whole number or a turn row's NULL,
    summing above zero.  Each row hands its four kinds on, a seat row whose harness told no kinds
    counting all its tokens as input.  A step holding a row of no model counts its points apart
    from its day's, with no tokens, as what that row ran is unknown: so none of it is fitted, a
    day with no token changing no rate (`rates.fitted`), while its plan's rise stays whole
    (`rates.counted`).  Read in one transaction of the history, so a row written meanwhile is in
    all reads or none.  A history that cannot answer, such as one whose readings keep no plan,
    gives no days."""
    ours = _ours(cfg)
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")     # one snapshot for the reads; in WAL no write waits
            active = shared_weeks(cfg, since, until, db=db) if meters is None else meters
            logins = _readings(db, active, since, until)
            if not logins:
                return []
            # Either table missing means no rows of its kind yet.
            kinds = _optional(db, "seat_usage", *rates.WEIGHTS)
            seats = (db.execute(f"SELECT account, event, model, at, tokens, {kinds} "
                                "FROM seat_usage WHERE at > ? AND at <= ?",
                                (since, until)).fetchall()
                     if db.execute("SELECT 1 FROM pragma_table_info('seat_usage')").fetchone()
                     else [])
            turns = (db.execute(f"SELECT account, turn, model, at, {', '.join(rates.WEIGHTS)} "
                                "FROM turn_usage WHERE at > ? AND at <= ?",
                                (since, until)).fetchall()
                     if db.execute("SELECT 1 FROM pragma_table_info('turn_usage')").fetchone()
                     else [])
    except (OSError, sqlite3.Error):
        return []
    # {(provider, account): [(at, model, tokens)]}: a row of no one provider's harness is under
    # provider None, no login's, so in no step
    ran = {}
    for account, event, model, at, tokens, *counts in seats:
        if (found := _seat(ours, event, tokens, counts)) is not None:
            provider, tokens = found
            ran.setdefault((provider, account), []).append((at, usage._text(model), tokens))
    for account, turn, model, at, *counts in turns:
        if (found := _turn(ours, turn, counts)) is not None:
            provider, tokens = found
            ran.setdefault((provider, account), []).append((at, usage._text(model), tokens))
    found = {}      # {(provider, account, plan, day, named): [points, {model: tokens}]}
    for login, readings in logins.items():
        kept = sorted(ran.get(login, []), key=lambda row: row[0])
        times = [at for at, *_ in kept]
        for (began, plan, _), (at, then, rise) in zip(readings, readings[1:]):
            if plan is None or plan != then or rise is None:
                continue
            step = kept[bisect_right(times, began):bisect_right(times, at)]
            named = all(model is not None for _, model, _ in step)
            day = found.setdefault((*login, plan, int(at // DAY), named),
                                   [Fraction(0), defaultdict(Counter)])
            day[0] += Fraction(rise)
            if named:
                for _, model, counts in step:
                    day[1][model].update(counts)
    return [(provider, plan, day, points, tokens)
            for (provider, _, plan, day, _), (points, tokens) in found.items()]


def before(cfg, until, weeks=4):
    """{provider: {account: [used or None, ...]}}: the most any weekly meter of each login, no
    model's own cap (`usage._own_cap`), read in each of the `weeks` spans of seven days before the
    week it is in at `until`, oldest first: None where no probe read one, and no login without any.
    Its week is the one named by the last probe of anything used in the `weeks` + 1 before `until`,
    as many whole weeks later as have passed since that ended; with none it begins at `until`.  A
    probe at or past the reset it names, an echo of a week that has ended, is none."""
    logins, found = {}, {}
    try:
        with closing(history._connect(readonly=True)) as db:
            for provider, account, meter, at, reset, used in db.execute(
                    "SELECT provider, account, meter, at, resets_at, used FROM meter_readings "
                    f"WHERE {_countable(db)} AND window_secs = ?",
                    (until - (weeks + 1) * WEEK, until, WEEK)):
                if not (((reset := _reset(reset)) and at >= reset)
                        or usage._own_cap(cfg, provider, {"name": meter})):
                    logins.setdefault((provider, account), []).append((at, reset, used))
    except (OSError, sqlite3.Error):
        return {}
    for (provider, account), probes in logins.items():
        _, ends = max(((at, reset) for at, reset, used in probes if used and reset),
                      default=(None, until))
        began = ends - WEEK if ends > until else until - (until - ends) % WEEK
        took = [None] * weeks
        for at, _, used in probes:
            span = int((at - began) // WEEK)        # -1 the last before its week, 0 the week itself
            if -weeks <= span < 0:
                took[span] = max(took[span] or 0, used)
        if took != [None] * weeks:
            found.setdefault(provider, {})[account] = took
    return found


def run_usage(cfg, since, until, fitted, *, meters=None):
    """{(run_id, role, at): rates.Usage} of the `turn_usage` rows in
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
                f"SELECT run_id, role, account, turn, model, at, {', '.join(rates.WEIGHTS)} "
                "FROM turn_usage WHERE at > ? AND at <= ?", (since, until)).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    rows = []
    for run_id, role, account, turn, model, at, *counts in turns:
        run_id, role = usage._text(run_id), usage._text(role)
        if run_id is not None and role is not None and (found := _turn(ours, turn, counts)) is not None:
            rows.append(((run_id, role, at), found[0], account, model, at, found[1]))
    return _valued(logins, fitted, rows)


# 1 Jan 2027, 11:00 UTC: from here on several models' final check counts an ask once (#7482). What
# reads this goes with it once no check from before is left in a window, on 31 January.
ASKS_ONCE = 1798801200


def seat_usage(cfg, since, until, fitted, *, meters=None):
    """`(by_seat, turns, checks)` of the seats in (since, until], from one snapshot, so a turn
    and the usage a tick kept with it count together: `by_seat`, {(orchestrator, effort):
    rates.Usage} of the seats' own `seat_usage` rows and {(orchestrator, effort, role): ...} of
    those of a role, a final check's (`seat_tokens.checked`), valued at `fitted`,
    `rates.fitted`'s exact rates; each `seat_turns` row's `(orchestrator, effort, harness, model,
    seconds)` whose seconds are a number, harness and model its `seat_turn_models` row's; and
    the `(model, effort, orchestrator_harness, orchestrator_model, gaps)` of each job's first
    `done_checks` row in the window: a session starts a job at its first check and at the first
    after one that found no gap, its checks from before the window too saying where one starts,
    and a name another `seat` takes, or one made since the last check there, is another session.
    A job is left out whose first check several models did by ASKS_ONCE, each its `checker_harness`
    (a model's own name can hold a comma): an ask each of them found missing counted for each.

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
            seat = _optional(db, "seat_usage", "orchestrator", "effort", "role", *rates.WEIGHTS)
            release = _optional(db, "done_checks", "orchestrator_harness", "orchestrator_model")
            checkers = _optional(db, "done_checks", "checker_harness")
            key = _optional(db, "done_checks", "seat")
            # a history no tick has made `seat_turn_models` in yet names no turn's harness or model
            models = ("seat_turn_models" if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'seat_turn_models'").fetchone()
                else "(SELECT NULL AS event, NULL AS harness, NULL AS model)")
            seats, turns, checks = (_readable(db, query, since, until) for query in (
                f"SELECT account, event, model, at, tokens, {seat} "
                "FROM seat_usage WHERE at > ? AND at <= ?",
                "SELECT orchestrator, effort, harness, model, seconds FROM seat_turns "
                f"LEFT JOIN {models} USING (event) "
                "WHERE at > ? AND at <= ? AND typeof(seconds) IN ('integer', 'real')",
                f"SELECT model, effort, {release}, gaps FROM (SELECT *, LAG(gaps, 1, 0) OVER one "
                f"= 0 OR LAG({key}) OVER one <> {key} OR LAG(at) OVER one < {key} AS starts "
                "FROM done_checks WINDOW one AS (PARTITION BY session ORDER BY at, rowid)) "
                f"WHERE at > ? AND at <= ? AND starts AND (at > {ASKS_ONCE} "
                f"OR COALESCE({checkers}, '') NOT LIKE '%,%')"))
    except (OSError, sqlite3.Error):
        return {}, [], []
    rows = []
    for account, event, model, at, tokens, orchestrator, effort, role, *counts in seats:
        if (found := _seat(ours, event, tokens, counts)) is not None:
            key = (orchestrator if isinstance(orchestrator, str) else None,
                   effort if isinstance(effort, str) else None)
            rows.append(((*key, role) if role is not None else key,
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
    `at` names, else its first reading after; where that names a plan with a rate in `fitted`
    for its model, its tokens take `rates.points` under `(provider, plan, model)`, summed
    exactly (a plan taking none not named), else, as for a row of provider None, its tokens are
    `unrated`."""
    times = {login: [at for at, *_ in readings] for login, readings in logins.items()}
    used = defaultdict(rates.Usage)
    for key, provider, account, model, at, tokens in rows:
        readings = logins.get((provider, account))
        plan = (readings[max(0, bisect_right(times[provider, account], at) - 1)][1]
                if readings else None)
        model = usage._text(model)
        rate = fitted.get((provider, plan), {}).get(model)
        entry = used[key]
        if rate is None:
            entry.unrated[model] += sum(tokens.values())
        elif points := rates.points(tokens, rate):
            entry.points[provider, plan, model] += points
    return used


def shared_weeks(cfg, since, until, *, db=None):
    """{(provider, account): (meter, window)} of each configured provider's logins' shared week,
    read once so `days`, `run_usage` and `seat_usage` select the same readings.  A login's week is
    the one the snapshot of usage names for it now (`usage.week_names`), whatever its window
    (None), though config.toml no longer lists it; a login it names none for, as one whose usage
    cannot be read now or one it no longer holds, takes the one meter no model's own cap
    (`usage._own_cap`) whose every countable reading (`_countable`) in [since, until] spans a
    week, of that window alone (`WEEK`), and none where its readings hold two or none."""
    configured = cfg["providers"]
    held = {name: prov for name, prov in staffing._cached_providers().items()
            if name in configured}
    weeks = {(provider, account or config.DEFAULT_ACCOUNT): (meter, None)
             for provider, accounts in usage.week_names(cfg, held).items()
             for account, meter in accounts.items() if usage._text(meter) is not None}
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


def _reset(value):
    """A reading's usable `resets_at` (a finite number above zero), else None."""
    value = usage._number(value)
    return value if value is not None and value > 0 else None


def _readings(db, meters, since, until):
    """{(provider, account): [(at, plan, rise)] in order} of each login's countable readings
    (`_countable`) of its shared week in [since, until] (`meters`, `of_week`).  A reading whose
    usable `resets_at` (`_reset`) had passed as it was read, or is over two hours (`RESET_SHIFT`)
    before its week's and names no other plan than it, is a late echo of an earlier week and
    dropped as no reading at all; one with no usable `resets_at` changes no week by it.  A new
    week begins at the first reading, at one naming another plan than the last one named, though
    it resets sooner (a plan that came back on 29 Dec 2026 ended its week a day before the one it
    had left, and five days of it read as echoes), at one whose usable `resets_at` is over two
    hours later than the week's, or at one reading over `RESET_DROP` points under the week's high,
    with `rise` None and the week's high set to it; every other reading's `rise` is what it passes
    the week's high before it, 0 where it does not.  Where none of the kept readings names a plan,
    as those kept before `usage._keep` took a reading's own, each is of the plan its login is on
    now (`usage.plan`)."""
    rows = db.execute(
        "SELECT provider, account, meter, window_secs, at, used, plan, resets_at "
        f"FROM meter_readings WHERE {_countable(db)} ORDER BY at, rowid",
        (since, until)).fetchall()
    logins, weeks = {}, {}      # weeks: {(provider, account): [high, week_reset, plan]}
    for provider, account, meter, spans, at, used, plan, resets_at in rows:
        login, plan = (provider, account), usage._text(plan)
        if not of_week(meters.get(login), meter, spans):
            continue
        reset, week = _reset(resets_at), weeks.get(login)
        if reset is not None and reset <= at:
            continue            # an echo of a week that has ended: no reading at all
        if week is None or None not in (plan, week[2]) and plan != week[2]:
            week, rise = [used, reset, plan], None
            weeks[login] = week
        elif week[1] is not None and reset is not None and week[1] - reset > RESET_SHIFT:
            continue            # late echo of an earlier week: no reading at all
        elif ((week[1] is not None and reset is not None and reset - week[1] > RESET_SHIFT)
              or week[0] - used > RESET_DROP):
            week[:2], rise = [used, reset], None
        else:
            if week[1] is None and reset is not None:
                week[1] = reset
            rise = used - week[0] if used > week[0] else 0
            if used > week[0]:
                week[0] = used
        week[2] = week[2] or plan
        logins.setdefault(login, []).append((at, plan, rise))
    for login, found in logins.items():
        if not any(plan for _, plan, _ in found):
            now = usage.plan(*login)
            logins[login] = [(at, now, rise) for at, _, rise in found]
    return logins


def _seat(ours, event, tokens, counts):
    """(provider, tokens) of a `seat_usage` row whose `tokens` is a whole number above zero, None
    for any other: the provider of its event's harness (`_tokens`), with any tokens its four kinds
    do not account for counted as input."""
    if type(tokens) is not int or tokens <= 0:
        return None
    ran_on = event.split(":", 1)[0] if isinstance(event, str) else None
    if (all(count is None or type(count) is int and count >= 0 for count in counts)
            and (total := sum(count or 0 for count in counts)) <= tokens):
        parts = [count or 0 for count in counts]
        parts[0] += tokens - total
    else:
        parts = [tokens, 0, 0, 0]
    return _tokens(ours, ran_on, parts)


def _turn(ours, turn, counts):
    """(provider, tokens) of a `turn_usage` row whose four counts are whole numbers (or NULL)
    summing above zero, None for any other: the provider of its `harness` receipt (`_tokens`),
    None where that is gone or unreadable."""
    if not all(count is None or type(count) is int and count >= 0 for count in counts):
        return None
    parts = [count or 0 for count in counts]
    if sum(parts) <= 0:
        return None
    try:
        ran_on = _harness(turn) if isinstance(turn, str) else None
    except ValueError:      # bytes no text decodes, or a NUL in its name
        ran_on = None
    return _tokens(ours, ran_on, parts)


def _tokens(ours, ran_on, counts):
    """(provider, tokens): the configured provider that alone runs harness `ran_on`, else None,
    and `counts` keyed by `rates.WEIGHTS`."""
    provider = next((name for name, match in ours.items() if match(ran_on)), None)
    return provider, dict(zip(rates.WEIGHTS, counts))
