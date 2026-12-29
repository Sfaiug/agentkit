"""Comparison estimates for one checkout's first-worker size and later growth in MiB."""

from collections import deque

from . import record


def forecast(lifetime_mb, k, starts, growth):
    """Replay oldest to newest, returning (startup, additional MiB per later launch).

    None in either position leaves that reservation at its existing value.
    """
    if not record.finite_number(lifetime_mb) or lifetime_mb <= 0:
        return None, None

    def estimate(readings, *, allow_zero=False):
        window = deque(maxlen=k)
        for mb in readings:
            if record.finite_number(mb) and (mb > 0 or allow_zero and mb == 0):
                window.append(mb)
        if len(window) < k:
            return None

        floor = sorted(window)[(3 * k - 1) // 4]  # nearest-rank upper quartile
        estimate_mb = lifetime_mb
        for mb in window:
            if mb > estimate_mb:
                estimate_mb = mb
            else:
                estimate_mb -= (estimate_mb - max(mb, floor)) / k
        return estimate_mb

    return estimate(starts), estimate(growth, allow_zero=True)
