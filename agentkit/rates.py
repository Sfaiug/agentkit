"""Points per million input tokens fitted from a plan's own weekly meters, one rate per model,
with every kind of token weighed by its list price (`WEIGHTS`).  The fit is exact, in fractions
of what it is handed, so no tolerance decides it.
"""

from collections import Counter, defaultdict
from fractions import Fraction

MILLION = 1_000_000
UNIT = 20
# Each kind's weight in twentieths of an input token (1, 1.25, 0.05, 5): the ratios of the list
# prices of every model ak's users ran in the last 30 days (Anthropic, OpenAI and Google alike).
# One model's list price has cache reads at half this weight; its own rate takes that up.  Kept
# as whole numbers so the fit stays exact.
WEIGHTS = {"input": 20, "cache_write": 25, "cache_read": 1, "output": 100}


class Usage:
    """Points by (provider, plan, model), the tokens they value by model, those whose plan had no
    rate too, and a seat's own turns' seconds by the (harness, model) each recorded."""

    def __init__(self):
        self.points = Counter()
        self.valued = Counter()
        self.unrated = Counter()
        self.seconds = Counter()

    def add(self, used, share=None):
        """Add a run's usage, or the exact share of a seat's usage its tasks account for."""
        # A share is an exact fraction, so the same tasks grouped two ways add up to one total,
        # and tokens whose plan has no rate yet are kept beside the points, never dropped, so an
        # amount that lacks them can say so.  The owner, 24 Nov 2026: "all spend we do shall flow
        # in the calcualtion and correctly split across the three roles. No token not taken into
        # account."  Asked on 13 Dec 2026 whether to estimate tokens with no rate instead of
        # marking the amount that lacks them: "Keep the mark".
        # A share of 1 is multiplied by too, as `matrix.dumped` rounds only fractions: a total left
        # whole could say less than the rounded part of it that went live.
        for kind, counts in vars(self).items():
            for key, value in getattr(used, kind).items():
                counts[key] += value if share is None else value * share

    def by_model(self):
        """What each model took of these points and tokens, empty for one that took none."""
        parts = defaultdict(Usage)
        for key, value in self.points.items():
            parts[key[2]].points[key] = value
        for model, tokens in self.valued.items():
            parts[model].valued[model] = tokens
        for model, tokens in self.unrated.items():
            parts[model].unrated[model] = tokens
        return parts

    def plans(self):
        """{(provider, plan): points}, every model's summed exactly."""
        plans = Counter()
        for (provider, plan, _), value in self.points.items():
            plans[provider, plan] += value
        return plans

    def as_json(self):
        """The ledger's public totals."""
        plans = {}
        for (provider, plan), value in self.plans().items():
            plans.setdefault(provider, {})[plan] = value
        return {"points": plans, "unrated": self.unrated.total()}


def lacking(unrated, valued):
    """Whether an amount says so that it leaves out the `unrated` of its tokens, as a hundredth or more
    has no rate yet: on 31 Dec 2026 four rows of ten were marked for a thousandth of theirs, and a mark
    that says nothing hides the one that does.  To a thousandth of a token: a kept count rounds its sums."""
    return unrated > 0 and round(99 * unrated - valued, 3) >= 0


def _weighed(tokens):
    """`tokens`'s counts weighed in twentieths of an input token."""
    return sum(count * WEIGHTS[kind] for kind, count in tokens.items())


def points(tokens, rate):
    """One model's tokens at its plan's fitted rate."""
    return _weighed(tokens) * rate / (MILLION * UNIT)


def counted(rise, tokens, fit):
    """The share of a plan's meter rise its tokens account for at the fitted rates."""
    # Asked when to see the comparison, the owner, 17 Nov 2026: "When I look".
    # Asked about one figure per plan, 16 Dec 2026: "Bring it back on Money".
    # That page went (`money.vat`): it is `counted` in `ak models --json` alone.
    if not rise or not fit:
        return None
    return sum(points(counts, fit[model]) for model, counts in tokens.items()) / rise


def fitted(days):
    """{(provider, plan): {model: rate}} in points per million input tokens, each kind weighed by
    `WEIGHTS`.  Fit non-negative rates by least squares over `week_meters.days`, each day counting
    half as much as one seven days later, in whole weeks before the plan's newest day with a token.
    Where the days cannot tell the plan's models apart, the plan has no rates."""
    # A provider changes what a token takes without saying so: one's model fell from 0.4-0.75
    # points per million tokens to 0.13 in a day (28 Nov 2026), and days weighed alike kept its
    # rate wrong for weeks.  Usage from before a change is valued at the rate of now.
    plans = {}
    for provider, plan, day, rise, tokens in days:
        found = plans.setdefault((provider, plan), [])
        if tokens:
            weighed = {model: _weighed(counts) for model, counts in tokens.items()}
            found.append((day, Fraction(rise), weighed))
    fits = {}
    for plan, found in plans.items():
        newest = max((day for day, *_ in found), default=None)
        fits[plan] = _least([(Fraction(1, 2 ** ((newest - day) // 7)), rise, weighed)
                             for day, rise, weighed in found])
    return fits


def _least(days):
    """`fitted`'s rates of one plan's [(weight, points, {model: twentieths})], by Lawson and
    Hanson's non-negative least squares: free one rate at a time, the one whose rise lowers the
    sum most, fit the free ones, and walk back to zero any that fit below it, until no held rate's
    rise lowers the sum.  Exact, so each step lowers the sum and it ends."""
    models = sorted({model for *_, tokens in days for model in tokens})
    # The sum's normal equations: gram[i][j] the days' tokens of models i and j multiplied,
    # weighed and summed, aimed[i] their points by model i's tokens likewise; the sum's slope along
    # rate i is twice gram[i] by the rates less aimed[i].
    gram = [[sum(weight * tokens.get(one, 0) * tokens.get(other, 0) for weight, _, tokens in days)
             for other in models] for one in models]
    aimed = [sum(weight * points * tokens.get(model, 0) for weight, points, tokens in days)
             for model in models]
    if _solved(gram, aimed, range(len(models))) is None:
        return {}
    rates, free = [Fraction(0)] * len(models), []
    while True:
        downhill = [aim - sum(g * rate for g, rate in zip(row, rates))
                    for row, aim in zip(gram, aimed)]
        held = [i for i in range(len(models)) if i not in free and downhill[i] > 0]
        if not held:
            return {model: rate * MILLION * UNIT for model, rate in zip(models, rates)}
        free.append(max(held, key=downhill.__getitem__))
        while True:
            best = _solved(gram, aimed, free)
            if all(best[i] > 0 for i in free):
                break
            # toward the free rates' best as far as none falls below zero; those it brings to
            # zero are held there
            step = min(rates[i] / (rates[i] - best[i]) for i in free if best[i] <= 0)
            rates = [rate + step * (best.get(i, 0) - rate) for i, rate in enumerate(rates)]
            free = [i for i in free if rates[i] > 0]
        rates = [best.get(i, Fraction(0)) for i in range(len(models))]


def _solved(gram, aimed, free):
    """{i: rate} of each of `free` solving the normal equations of those rates alone, the rest at
    zero, by Gauss-Jordan elimination; None where they have no one solution."""
    rows = [[gram[i][j] for j in free] + [aimed[i]] for i in free]
    for col in range(len(rows)):
        pivot = next((n for n in range(col, len(rows)) if rows[n][col]), None)
        if pivot is None:
            return None
        rows[col], rows[pivot] = rows[pivot], rows[col]
        for n, row in enumerate(rows):
            if n != col and row[col]:
                rows[n] = [a - row[col] / rows[col][col] * b for a, b in zip(row, rows[col])]
    return {i: row[-1] / row[n] for n, (i, row) in enumerate(zip(free, rows))}
