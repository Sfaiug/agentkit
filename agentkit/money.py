"""Monthly prices per plan.  A price under `[money.paid.<currency>.<provider>]` is used as
written.  Otherwise the harness's list price for that plan in that currency applies, with
`[money] vat` added to the cent, a half cent up.  No price is converted from another currency.
"""

import contextlib
import decimal
import math
import os
import re
import sqlite3

from . import config, history, logins

# Each currency `[money] currency` may name, and the table of a harness's manifest holding each
# plan its `login-end` names at its list price a month in that currency before tax.
TABLES = {"USD": "plans", "EUR": "plans_eur"}
MAX_PRICE = 1_000_000


def currency(cfg):
    """`[money] currency` of `cfg`, USD where it names none; config.load refuses any other."""
    return cfg.get("money", {}).get("currency", "USD")


def vat(cfg):
    """`[money] vat` of `cfg`, or None where it names none; config.load refuses any other.

    One rate for every subscription, set on the Money page and asked nowhere else.  The owner,
    24 Nov 2026, wanted adding a subscription to ask "has a business or not, busienss means no
    vat" and which plan; asked on 11 Dec 2026 whether to keep the plan read from the login and
    VAT as this one row instead: "Keep as is"."""
    return cfg.get("money", {}).get("vat")


def typed(cfg, provider, plan, paid="USD"):
    """The price kept in `[money.paid.<currency>.<provider>]` for one login of `provider` on
    `plan` in `paid`, or None where none is kept."""
    table = cfg.get("money")
    for key in ("paid", paid, provider):
        table = table.get(key) if isinstance(table, dict) else None
    return _price(table.get(plan)) if isinstance(table, dict) else None


def parse(text, most=MAX_PRICE):
    """`text` as a price a month, or with `most` 100 a `vat` percent: digits, with at most two
    more after one `.`, at most `most`, int where whole else float; None for anything else.  0 is
    a price: a plan that ended can go on as a free one no manifest names."""
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", text):
        return None
    value = decimal.Decimal(text)
    if value > most:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


# The owner, 12 Dec 2026, on a price by login: "Drop it",
# "price is per sub type, whcih can differ between logins".
def price(cfg, provider, plan, paid="USD"):
    """What one login of `provider` on `plan` costs a month in `paid`, or None."""
    given = typed(cfg, provider, plan, paid)
    if given is not None:
        # A typed price is what its owner pays, so `[money] vat` adds nothing to it.  The owner,
        # 24 Nov 2026: "user should be able to choose between net or vat included"; asked on
        # 13 Dec 2026 whether the rate is added to a price they typed too: "Keep as typed".
        return given
    listed = config.manifest(logins.harness(cfg, provider)).get(TABLES[paid])
    found = _price(listed.get(plan)) if isinstance(listed, dict) else None
    rate = vat(cfg)
    if found is None or rate is None:
        return found
    return _with_vat(found, rate)


def _with_vat(found, rate):
    """`found` with `rate` percent added, rounded to the cent (a half cent up), int where whole
    else float.  Exact in decimal integers so neither a manifest price nor a written rate near a
    half-cent boundary ever crosses it."""
    f_sign, f_coeff, f_ndigits, f_exp = config.parse_decimal(found)
    _, r_coeff, r_ndigits, r_exp = config.parse_decimal(rate)
    if f_coeff == 0 or f_sign < 0:
        return 0
    f_mag = f_ndigits - 1 + f_exp
    if f_mag < -3:      # under $0.001, even +100% is under 0.2 cents
        return 0
    r_mag = r_ndigits - 1 + r_exp
    if r_coeff == 0 or f_mag + r_mag + 2 <= min(f_exp + 2, -1):
        e1 = f_exp + 2
        scale = max(0, -e1)
        total = f_coeff * 10 ** (e1 + scale)
    else:
        e1, e2 = f_exp + 2, f_exp + r_exp
        scale = max(0, -e1, -e2)
        total = f_coeff * 10 ** (e1 + scale) + f_coeff * r_coeff * 10 ** (e2 + scale)
    unit = 10 ** scale
    cents = (2 * total + unit) // (2 * unit)
    return cents // 100 if cents % 100 == 0 else cents / 100


def month(cfg, plans):
    """`ak models --json`'s `money`: `currency`, and what one login of each plan of each provider
    `plans` ({provider: {plan: ...}}) names costs a month in it."""
    paid = currency(cfg)
    return {"currency": paid, "month": {
        provider: {plan: price(cfg, provider, plan, paid) for plan in found}
        for provider, found in plans.items()}}


def _price(value):
    """`value`, as the table holds it, when it is a finite number (no boolean) from 0 to
    MAX_PRICE, else None."""
    if type(value) is int or isinstance(value, float) and math.isfinite(value):
        return value if 0 <= value <= MAX_PRICE else None
    return None


_READ = object()
_BEFORE = {}    # (provider, account) -> (plan, history stamp, plan before or None)


def _mark(path, header=False):
    """Stats and SQLite change counter of `path`, or None if unreadable."""
    try:
        st = os.stat(path)
        change = None
        if header and st.st_size >= 28:
            with open(path, "rb") as handle:
                handle.seek(24)
                change = handle.read(4)
        return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, change
    except OSError:
        return None


def plan_before(cfg, provider, account=None, plan=_READ):
    """Plan `provider`'s `account` was on before `plan` (`usage.plan` when omitted), while `plan`
    is known and `price` is None in `cfg`'s currency (0 is priced); else None."""
    if plan is _READ:
        from . import usage
        plan = usage.plan(provider, account)
    if not isinstance(plan, str) or not plan or price(cfg, provider, plan, currency(cfg)) is not None:
        return None
    account, db = account or config.DEFAULT_ACCOUNT, str(history.path())
    with contextlib.suppress(RuntimeError):
        db = os.path.realpath(db)
    stamp = db, _mark(db, True), _mark(f"{db}-wal")
    cached = _BEFORE.get((provider, account))
    if cached is not None and cached[:2] == (plan, stamp):
        return cached[2]
    before = None
    if stamp[1] is not None:
        with contextlib.suppress(OSError, sqlite3.Error), \
                contextlib.closing(history._connect(readonly=True)) as conn:
            row = conn.execute(
                "SELECT plan FROM meter_readings WHERE provider = ? AND account = ? "
                "AND plan IS NOT NULL AND plan != '' AND plan != ? ORDER BY at DESC LIMIT 1",
                (provider, account, plan)).fetchone()
            before = row[0] if row and isinstance(row[0], str) and row[0] else None
    _BEFORE[provider, account] = (plan, stamp, before)
    return before
