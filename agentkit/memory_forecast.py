"""Comparison estimates for one checkout's first-worker size and later growth in MiB."""

from contextlib import closing, suppress
import math
import sqlite3

from . import history, launch_memory, record


def forecast(lifetime_mb, k, starts, growth):
    """Replay oldest to newest, returning (startup, additional MiB per later launch).

    None in either position leaves that reservation at its existing value.
    """
    if not record.finite_number(lifetime_mb) or lifetime_mb <= 0 or type(k) is not int or k <= 0:
        return None, None

    def estimate(readings, *, allow_zero=False):
        valid = [mb for mb in readings
                 if record.finite_number(mb) and (mb > 0 or allow_zero and mb == 0)]
        if len(valid) < k:
            return None

        estimate_mb = lifetime_mb
        for i, mb in enumerate(valid, 1):
            if mb > estimate_mb:
                estimate_mb = mb
            else:
                # Replay uses only evidence seen so far; later readings never reprice earlier steps.
                estimate_mb -= (estimate_mb - mb) / max(4, math.ceil(math.sqrt(i)))
        floor = sorted(valid[-k:])[(3 * k - 1) // 4]  # nearest-rank upper quartile
        return max(estimate_mb, floor)

    return estimate(starts), estimate(growth, allow_zero=True)


def _evidence(prices, starters, at):
    from . import memory_comparison
    launches, pending = [], {}
    if not starters or prices.until is None:
        return launches, pending
    # History may have been read after the poll we will score.
    until = prices.until if at is None else min(at, prices.until)
    with suppress(OSError, sqlite3.Error), closing(history._connect(readonly=True)) as db:
        for i, (holder, stamp, measured, _, *evidence) in enumerate(starters):
            if stamp is ...:    # the gate could not read the stamp
                continue
            inode = evidence[0] if evidence else None
            cutoff_ns = evidence[1] if len(evidence) > 1 else None
            snapshot = evidence[2] if len(evidence) > 2 else ...
            if snapshot is ... and measured is not None and (not record.finite_number(measured) or measured < 0):
                continue
            with suppress(sqlite3.Error, UnicodeError, OverflowError):
                if stamp is None:
                    if grant := memory_comparison.pending(db, holder, until):
                        pending[i] = grant
                    continue
                launch = launch_memory.current(db, holder, stamp, prices.since, until, inode, cutoff_ns)
                if launch:
                    first, key = launch
                    if snapshot is ...:
                        credit, snapshot = measured, None
                    else:
                        credit = launch_memory.matched_peak(snapshot, holder, first, key)
                    launches.append((i, history._checkout_path(holder.get("repo")), credit, first, key, snapshot))
    return launches, pending


def distinct_starters(starters):
    # A run can appear again through runs/latest. Keep holders without a usable id separate.
    return {record.text(item[0], "run_id") or i: item for i, item in enumerate(starters)}.values()


TRIAL_REPO = "trial_repo"


def _incoming_checkout(state):
    """Exact checkout for an incoming run's trial price; a settled `repo` always wins."""
    if (repo := state.get("repo")) is not None:
        return history._checkout_path(repo)
    if record.text(state, "review_pr"):
        return history._checkout_path(state.get(TRIAL_REPO))
    return None


def project(prices, state, peak, starters, *, at=None):
    """Trial incoming peak and remaining reservations, with details for identified launches and grants."""
    starters = distinct_starters(starters)
    incoming = _incoming_checkout(state)
    continuing = launch_memory.continuing(state)
    launches, pending = _evidence(prices, starters, at)
    wanted = {repo for _, repo, *_ in launches if repo}
    if incoming:
        wanted.add(incoming)
    inputs = history.forecast_inputs(prices, wanted)
    predictions = {repo: forecast(prices.get(repo, prices.global_peak), prices.k, *streams)
                   for repo, streams in inputs.items()}
    price = predictions.get(incoming, (None, None))[1 if continuing else 0]
    remaining = [live for _, _, _, live, *_ in starters]
    details = [None] * len(starters)
    for i, grant in pending.items():
        # A run high before launch can belong to a previous process or slot.
        remaining[i] = grant["estimate_mb"]
        details[i] = grant
    for i, repo, credit, first, key, snapshot in launches:
        start, growth = predictions.get(repo, (None, None))
        poll_peak = credit if snapshot is not None else None
        if first and start is not None:
            # Only credit this launch's peak from the gate's read; later samples or an earlier
            # process's lifetime high cannot reduce its reservation.
            remaining[i] = max(0, start - (credit or 0))
            details[i] = dict(key, startup_mb=start)
            if poll_peak is not None:
                details[i]["peak_at_poll_mb"] = poll_peak
        elif not first and growth is not None:
            remaining[i] = growth
            details[i] = dict(key, growth_mb=growth)
            if poll_peak is not None:
                details[i]["peak_at_poll_mb"] = poll_peak
        elif snapshot is None or credit is not None:
            # A missing sample permits comparison from baseline. A conflicting one does not.
            field = "startup_mb" if first else "growth_mb"
            details[i] = {**key, field: None, "peak_at_poll_mb": poll_peak}

    starting = sum(remaining), sum(mb > 0 for mb in remaining)
    incoming_detail = dict(growth_mb=price) if continuing else dict(startup_mb=price)
    return peak if price is None else price, starting, dict(incoming_detail, starters=details)
