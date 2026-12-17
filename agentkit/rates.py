"""Points per million tokens fitted from a plan's own weekly meters.  Each model gets one rate
for output and one for input, cache writes and cache reads together.  On 98 login-days of one
plan held out in six folds, separating output cut the error per login-day from 11.0 points to
6.6.  Four rates per model gave the same 6.6 and required twice as many independent columns.
The fit is exact, in fractions of what it is handed, so no tolerance decides it.
"""

from collections import Counter, defaultdict
from fractions import Fraction

MILLION = 1_000_000


class Usage:
    """Points by (provider, plan, model) and tokens by model where its plan had no rate."""

    def __init__(self):
        self.points = Counter()
        self.unrated = Counter()

    def add(self, used, share=1):
        """Add a run's usage, or the exact share of a seat's usage its tasks account for."""
        # A share is an exact fraction, so the same tasks grouped two ways add up to one total,
        # and tokens whose plan has no rate yet are kept beside the points, never dropped, so an
        # amount that lacks them can say so.  The owner, 24 Nov 2026: "all spend we do shall flow
        # in the calcualtion and correctly split across the three roles. No token not taken into
        # account."  Asked on 13 Dec 2026 whether to estimate tokens with no rate instead of
        # marking the amount that lacks them: "Keep the mark".
        if share:
            for counts, part in ((self.points, used.points), (self.unrated, used.unrated)):
                for key, value in part.items():
                    counts[key] += value * share

    def by_model(self):
        """What each model took of this usage, empty for one that took none."""
        parts = defaultdict(Usage)
        for key, value in self.points.items():
            parts[key[2]].points[key] = value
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


def points(tokens, by_kind):
    """One model's tokens at its plan's fitted rates."""
    return sum(count * by_kind[kind] for kind, count in tokens.items()) / MILLION


def counted(rise, tokens, fit):
    """The share of a plan's meter rise its tokens account for at the fitted rates."""
    # Asked when to see the comparison, the owner, 17 Nov 2026: "When I look".
    # Asked about one figure per plan, 16 Dec 2026: "Bring it back on Money".
    if not rise or not fit:
        return None
    return sum(points(counts, fit[model]) for model, counts in tokens.items()) / rise


def fitted(days):
    """{(provider, plan): {model: {"output": rate, "other": rate}}} in points per million.
    Fit non-negative rates by least squares over `week_meters.days`.  Where the columns are
    linearly dependent, fit one rate per model on its daily totals for the whole plan.
    Where those too are dependent, the plan has no rates."""
    plans = {}
    for provider, plan, points, tokens in days:
        plans.setdefault((provider, plan), []).append((Fraction(points), tokens))
    return {plan: _fit(found) for plan, found in plans.items()}


def _fit(days):
    split = [(points, {(model, kind): count for model, counts in tokens.items()
                       for kind, count in counts.items()}) for points, tokens in days]
    rates = {}
    for (model, kind), rate in _least(split).items():
        rates.setdefault(model, {})[kind] = rate
    if rates:
        return rates
    totals = [(points, {model: sum(counts.values()) for model, counts in tokens.items()})
              for points, tokens in days]
    return {model: {"output": rate, "other": rate} for model, rate in _least(totals).items()}


def _least(days):
    """`fitted`'s rates of one plan's [(points, {column: tokens})], by Lawson and Hanson's
    non-negative least squares: free one rate at a time, the one whose rise lowers the sum most,
    fit the free ones, and walk back to zero any that fit below it, until no held rate's rise
    lowers the sum.  Exact, so each step lowers the sum and it ends."""
    models = sorted({model for _, tokens in days for model in tokens})
    # The sum's normal equations: gram[i][j] the days' tokens of models i and j multiplied and
    # summed, aimed[i] their points by model i's tokens; the sum's slope along rate i is twice
    # gram[i] by the rates less aimed[i].
    gram = [[Fraction(sum(tokens.get(one, 0) * tokens.get(other, 0) for _, tokens in days))
             for other in models] for one in models]
    aimed = [sum(points * tokens.get(model, 0) for points, tokens in days) for model in models]
    if _solved(gram, aimed, range(len(models))) is None:
        return {}
    rates, free = [Fraction(0)] * len(models), []
    while True:
        downhill = [aim - sum(g * rate for g, rate in zip(row, rates))
                    for row, aim in zip(gram, aimed)]
        held = [i for i in range(len(models)) if i not in free and downhill[i] > 0]
        if not held:
            return {model: rate * MILLION for model, rate in zip(models, rates)}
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
