"""Keep both answers to a queue-head poll for comparison with later worker launches.

The gate has already decided and unlocked. Only memory prices change in the replay.
"""

from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import ExitStack, closing
from itertools import groupby
import json
import sqlite3
import time

from . import history, launch_memory, launch_samples, memory_forecast, record, waiter


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_comparisons (
    run_id TEXT, queue_since REAL, at REAL, incoming_boot TEXT,
    slot_started_at REAL, slot_boot TEXT,
    admitted INTEGER, trial_admitted INTEGER,
    free_mb REAL, min_free_mb REAL,
    peak_mb REAL, starting_mb REAL, starting_count INTEGER,
    trial_peak_mb REAL, trial_starting_mb REAL, trial_starting_count INTEGER,
    startup_mb REAL, starters TEXT
)
"""


# A burst of 13 checkout writers took up to 486 ms. Fit as many full 32 ms retries
# as waiter.connect's two seconds allow. A blocking flock could strand the launch
# behind a stopped writer.
_WRITE_BACKOFF = (0.001, 0.002, 0.004, 0.008, 0.016) + (0.032,) * 61


def _sqlite_busy(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return type(code) is int and (code & 0xFF) == sqlite3.SQLITE_BUSY


def _keep(row):
    path = history.path()
    since = time.time() - history.READINGS_KEPT_FOR
    marks = ",".join("?" * len(row))
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        for delay in (*_WRITE_BACKOFF, None):
            with ExitStack() as held:
                try:
                    held.enter_context(waiter.writing(path, wait=False))
                    # As in waiter.connect, never checkpoint under the writer lock.
                    db.execute("PRAGMA synchronous=NORMAL")
                    db.execute("PRAGMA wal_autocheckpoint=0")
                    db.execute("BEGIN IMMEDIATE")
                except BlockingIOError:
                    if delay is None:
                        return None
                except sqlite3.OperationalError as exc:
                    if not _sqlite_busy(exc):
                        raise
                    if delay is None:
                        return None
                else:
                    with db:
                        db.execute(_SCHEMA)
                        db.execute("CREATE INDEX IF NOT EXISTS memory_comparisons_at ON memory_comparisons(at)")
                        db.execute("CREATE INDEX IF NOT EXISTS memory_grants "
                                   "ON memory_comparisons(run_id, slot_boot, slot_started_at) WHERE admitted=1")
                        saved = db.execute(f"INSERT INTO memory_comparisons VALUES ({marks})", row)
                        db.execute("DELETE FROM memory_comparisons WHERE at < ?", (since,))
                        return saved.lastrowid if saved.rowcount else None
            time.sleep(delay)


def _queue_start(value, at):
    if record.finite_number(value) and 0 < value <= at:
        return float(value)


def observe(decision):
    peak, starting, details = memory_forecast.project(
        decision.prices, decision.state, decision.peak, decision.starters, at=decision.at)
    holders = memory_forecast.distinct_starters(decision.starters)
    starters = [dict(run_id=record.text(holder.state, "run_id"), role=record.text(holder.state, "step"),
                     slot_started_at=holder.state["slot_started_at"] if projection else None,
                     remaining_mb=holder.remaining_mb, measured_mb=holder.measured_mb, projection=projection,
                     **(dict(cutoff_ns=holder.cutoff_ns) if projection and "pending" not in projection
                        and type(holder.cutoff_ns) is int and holder.cutoff_ns >= 0 else {}),
                     **(dict(credit_mb=holder.measured_mb) if projection and projection.get("startup_mb") is not None
                        and getattr(holder, "launch_peak", ...) is ...
                        and record.finite_number(holder.measured_mb) and holder.measured_mb > 0 else {}))
                for holder, projection in zip(holders, details["starters"], strict=True)]
    if "growth_mb" in details:
        startup_mb = None
        detail = dict(incoming=dict(kind="growth", growth_mb=details["growth_mb"]), starters=starters)
    else:
        startup_mb = details["startup_mb"]
        detail = starters
    # Priority work can reset the head's queue_since while the same run is still queued.
    queued_at = _queue_start(decision.state.get("queued_at"), decision.at)
    rowid = _keep((decision.run_id or None, queued_at, decision.at, record.process_boot(decision.state),
                   decision.slot_started_at, decision.slot_boot, decision.admitted, decision.admits(peak, starting),
                   decision.free_mb, decision.min_free_mb, decision.peak, *decision.starting, peak, *starting,
                   startup_mb, json.dumps(detail, separators=(",", ":"), allow_nan=False)))
    if decision.admitted and rowid is not None:
        launch_memory.granted(decision, rowid, queued_at)


def _shortfall(estimate, observed):
    if not record.finite_number(estimate) or estimate < 0:
        return None
    return dict(estimate_mb=estimate, observed_mb=observed, shortfall_mb=max(0, observed - estimate))


def _result(launch, estimate, observed, **details):
    if score := _shortfall(estimate, observed):
        return dict(run_id=launch["run_id"], boot=launch["boot"], role=launch["role"],
                    launched_ns=launch["launched_ns"], observed_ns=launch["observed_ns"],
                    **score, **details)


def _score(launch, estimate):
    if launch["first"]:
        if estimate == 0:
            return None
        return _result(launch, estimate, launch["peak_mb"], kind="startup")
    return _result(launch, estimate, launch["growth_mb"], kind="growth")


def _index_samples(launch_readings, by_key):
    """Precompute per-launch times, readings and suffix maxima once so each poll only bisects."""
    indexed = {}
    for key, readings in launch_readings.items():
        if not (n := len(readings)):
            continue
        launch_peak = by_key[key]["peak_mb"]
        times, values, later = [0] * n, [None] * n, [None] * n
        seen, best, peak, has_conflict = set(), None, 0, False
        for i in range(n - 1, -1, -1):
            times[i], mb = readings[i]
            values[i] = mb
            if mb is None:
                has_conflict = True
            else:
                seen.add(mb)
                peak = max(peak, mb)
                best = (times[i], mb) if best is None or mb >= best[1] else best
            # A later conflict cannot exceed a reading that already equals the completed launch peak.
            later[i] = best if best and (not has_conflict or best[1] == launch_peak) else None
        indexed[key] = times, values, later, seen if peak == launch_peak else None
    return indexed


def _since_poll(launch, peak_at_poll, cutoff_ns=None, indexed=None):
    peak = launch["peak_mb"]
    if peak_at_poll is not None and not (record.finite_number(peak_at_poll) and 0 < peak_at_poll <= peak):
        return None
    if cutoff_ns is None:
        return False if peak_at_poll is None else (
            peak - peak_at_poll, dict(basis="since_poll", peak_at_poll_mb=peak_at_poll))
    if not indexed or (split := bisect_right(indexed[0], cutoff_ns)) == 0:
        return False if peak_at_poll is None else None
    times, values, later, seen = indexed
    if (seen is None or (peak_at_poll is not None and peak_at_poll not in seen)
            or split >= len(times) or (sample_mb := values[split - 1]) is None or not (peak_after := later[split])):
        return None
    later_ns, later_mb = peak_after
    return max(0, later_mb - sample_mb), dict(
        basis="since_sample", peak_at_poll_mb=peak_at_poll,
        sample_at_poll_mb=sample_mb, sample_at_poll_ns=times[split - 1],
        later_peak_mb=later_mb, later_peak_ns=later_ns)


def _fallback(launch, remaining, peak_at_poll, cutoff_ns=None, indexed=None):
    peak, growth = launch["peak_mb"], launch["growth_mb"]
    measured = _since_poll(launch, peak_at_poll, cutoff_ns, indexed)
    if measured is False:
        observed, detail = growth, dict(basis="launch_growth", peak_at_poll_mb=None)
    elif measured is not None:
        observed, detail = measured
    else:
        return None
    return _result(launch, remaining, observed, kind="fallback", first=bool(launch["first"]),
                   **detail, peak_mb=peak, growth_mb=growth)


def _after_poll(launch, estimate, peak_at_poll, cutoff_ns=None, indexed=None, credit=None):
    if not (measured := _since_poll(launch, peak_at_poll, cutoff_ns, indexed)):
        return None
    observed, detail = measured
    reserved = max(0, estimate - ((peak_at_poll if credit is None else credit) or 0)) if launch["first"] else estimate
    if score := _shortfall(reserved, observed):
        return dict(**detail, **score)


def _boot(row):
    # A grant refreshes the process identity. Its incoming receipt can predate a reboot.
    if row["admitted"] in (0, 1):
        return record.text(row, "slot_boot" if row["admitted"] else "incoming_boot")


def _episode(row):
    run, boot = record.text(row, "run_id"), row["boot"]
    if run and boot and (queued_at := _queue_start(row["queue_since"], row["at"])):
        return run, boot, queued_at


def _price(row, kind, estimate):
    price = row["trial_peak_mb"]
    if not record.finite_number(price) or price != (row["peak_mb"] if estimate is None else estimate):
        return None
    if price > 0 or price == 0 and kind == "growth" and estimate is not None:
        return price


def _incoming(row, kind, estimate, grants, launches):
    price = _price(row, kind, estimate)
    if price is None:
        return None
    if row["admitted"] == 1:
        grant = row
    elif row["admitted"] == 0:
        match = grants.get(_episode(row))
        # An explicit retry link proves continuity even if the scope lookup
        # failed while pricing the grant. Startup has no such link.
        if not match or kind == "startup" and match[0] != kind:
            return None
        grant = match[1]
    else:
        return None
    slot = grant["slot_started_at"]
    if record.finite_number(slot) and slot >= grant["at"]:
        key = row["run_id"], grant["slot_boot"], slot
        if kind == "growth":
            key += grant["rowid"], grant["queue_since"]
        launch = launches.get(key)
        if launch and (score := _score(launch, price)):
            return dict(score, fallback=estimate is None, delayed=not row["admitted"], grant_at=grant["at"])


_PENDING_KEYS = frozenset(("run_id", "boot", "pending", "grant_id", "grant_at",
                           "queue_since", "kind", "estimate_mb", "fallback"))
_GRANT_BATCH = 200


def _pending_spec(item, projection, row, run, boot):
    if projection.keys() != _PENDING_KEYS or projection["pending"] is not True:
        return None
    slot, grant_at, at = item.get("slot_started_at"), projection["grant_at"], row["at"]
    grant_id, queued = projection["grant_id"], projection["queue_since"]
    kind, fallback, estimate = projection["kind"], projection["fallback"], projection["estimate_mb"]
    if not (record.finite_number(slot) and 0 < slot <= at
            and record.finite_number(grant_at) and 0 < grant_at <= slot and grant_at < at
            and type(grant_id) is int and grant_id > 0 and type(fallback) is bool
            and kind in ("startup", "growth")
            and (queued is None or _queue_start(queued, grant_at) is not None)
            and record.finite_number(estimate)
            and (estimate > 0 or estimate == 0 and kind == "growth" and not fallback)):
        return None
    try:
        run.encode(), boot.encode()
    except UnicodeEncodeError:
        return None
    return kind, slot, grant_id, queued, estimate, fallback, grant_at


def _pending(item, projection, row, run, boot, launches, pending_grants):
    if not (spec := _pending_spec(item, projection, row, run, boot)):
        return None
    kind, slot, grant_id, queued, estimate, fallback, grant_at = spec
    if pending_grants.get((grant_id, run, boot, slot)) != projection:
        return None
    key = (run, boot, slot) if kind == "startup" else (run, boot, slot, grant_id, queued)
    launch = launches[kind].get(key)
    # A worker already launched before this poll cannot prove a pending reservation.
    if (not launch or launch["launched_ns"] < launch_memory._ns(row["at"], round_up=True)
            or row["at"] > launch["finished_at"]):
        return None
    if score := _score(launch, estimate):
        return dict(score, pending=True, fallback=fallback, grant_at=grant_at)


def _starter(item, launches, pending_grants, by_key, launch_readings, row, lower, upper):
    if not isinstance(item, dict) or "projection" not in item:
        return None
    run, role = record.text(item, "run_id"), record.text(item, "role")
    projection = item["projection"]
    if projection is None:
        remaining = item.get("remaining_mb")
        if not record.finite_number(remaining) or remaining < 0:
            return None
        # JSON accepts lone surrogates. Fallback names have no launch key to validate them.
        try:
            (run or "").encode()
            (role or "").encode()
        except UnicodeEncodeError:
            return None
        return dict(run_id=run, role=role, kind="fallback", remaining_mb=remaining)
    if not isinstance(projection, dict) or not run or run != projection.get("run_id"):
        return None
    boot = row["boot"]
    if not boot or boot != projection.get("boot"):
        return None
    if "pending" in projection:
        return _pending(item, projection, row, run, boot, launches, pending_grants)
    stamp, observed = projection.get("launched_ns"), projection.get("observed_ns")
    if type(stamp) is not int or type(observed) is not int or not lower < stamp <= upper:
        return None
    launch_key = run, boot, stamp, observed
    launch = by_key.get(launch_key)
    if not launch or role != launch["role"] or row["at"] >= launch["finished_at"]:
        return None
    # The sample can arrive after the poll. Older comparisons did not save the slot.
    if "slot_started_at" in item and item["slot_started_at"] != launch["slot_started_at"]:
        return None
    price = "startup_mb" if launch["first"] else "growth_mb"
    if projection.keys() & {"startup_mb", "growth_mb"} != {price}:
        return None
    estimate = projection[price]
    if "peak_at_poll_mb" in projection or "cutoff_ns" in item or "credit_mb" in item:
        if not record.finite_number(item.get("slot_started_at")):
            return None
        peak_at_poll = projection.get("peak_at_poll_mb")
        cutoff_ns = item["cutoff_ns"] if "cutoff_ns" in item else None
        if "cutoff_ns" in item and (type(cutoff_ns) is not int or cutoff_ns < launch["observed_ns"]):
            return None
        credit = item["credit_mb"] if "credit_mb" in item else None
        if "credit_mb" in item and not (launch["first"] and estimate is not None and peak_at_poll is None and record.finite_number(credit) and credit >= 0):
            return None
        indexed = launch_readings.get(launch_key) if cutoff_ns is not None else None
        if estimate is None:
            return _fallback(launch, item.get("remaining_mb"), peak_at_poll, cutoff_ns, indexed)
        score = _score(launch, estimate)
        if score is None or (peak_at_poll is not None and not (
                record.finite_number(peak_at_poll) and 0 < peak_at_poll <= launch["peak_mb"])):
            return None
        after = _after_poll(launch, estimate, peak_at_poll, cutoff_ns, indexed, credit)
        return dict(score, after_poll=after) if after is not None else score
    return _score(launch, estimate)


def _fields(pairs):
    # A repeated key invalidates this object without losing the other starters in the poll.
    fields = dict(pairs)
    return fields if len(fields) == len(pairs) else {}


def _detail(row):
    # Earlier rows and ordinary startups store a list; continuing retries store a typed object.
    raw = row["starters"]
    if not isinstance(raw, str):
        return None, None, None
    try:
        parsed = json.loads(raw, object_pairs_hook=_fields)
    except (ValueError, RecursionError):
        return None, None, None
    if isinstance(parsed, list):
        return "startup", row["startup_mb"], parsed
    if not isinstance(parsed, dict) or parsed.keys() != {"incoming", "starters"}:
        return None, None, None
    incoming, starters = parsed["incoming"], parsed["starters"]
    if not (isinstance(incoming, dict) and isinstance(starters, list)
            and incoming.keys() == {"kind", "growth_mb"} and incoming["kind"] == "growth"):
        return None, None, None
    growth = incoming["growth_mb"]
    if growth is not None and (not record.finite_number(growth) or growth < 0):
        return None, None, None
    if row["startup_mb"] is not None or row["incoming_boot"] != row["boot"]:
        return None, None, starters
    return "growth", growth, starters


def _grant_projection(row, run, boot, slot):
    at, queued = row["at"], row["queue_since"]
    if not (record.finite_number(at) and 0 < at <= slot):
        return None
    if queued is not None and _queue_start(queued, at) is None:
        return None
    kind, estimate, _ = _detail(row)
    if kind and (price := _price(row, kind, estimate)) is not None:
        return dict(run_id=run, boot=boot, pending=True, grant_id=row["rowid"], grant_at=at,
                    queue_since=queued, kind=kind, estimate_mb=price, fallback=estimate is None)


def pending(db, state, until):
    """Keep the original reservation before a slot has any launch evidence."""
    run, boot, slot = record.text(state, "run_id"), record.process_boot(state), state.get("slot_started_at")
    if not (run and boot and record.finite_number(slot) and 0 < slot <= until):
        return None
    # A clock correction can repeat a slot. Even a damaged second grant makes the match ambiguous.
    cursor = db.execute("SELECT rowid, at, queue_since, incoming_boot, slot_boot AS boot, "
                        "peak_mb, trial_peak_mb, startup_mb, starters "
                        "FROM memory_comparisons INDEXED BY memory_grants "
                        "WHERE admitted=1 AND run_id=? AND slot_boot=? AND slot_started_at=? LIMIT 2",
                        (run, boot, slot))
    cursor.row_factory = sqlite3.Row
    rows = cursor.fetchall()
    if len(rows) != 1:
        return None
    row, = rows
    # The current grant may have missed the write, leaving just the previous episode.
    entered = state.get("queued_at")
    if (row["queue_since"] != entered or type(entered) is bool
            or not (record.finite_number(row["at"]) and row["at"] < until)):
        return None
    return _grant_projection(row, run, boot, slot)


def _pending_keys(rows, details):
    # A pending poll can arrive after evaluate(since) even when its grant predates since.
    for row, (_, _, items) in zip(rows, details):
        boot = row["boot"]
        if not (boot and items):
            continue
        for item in items:
            if (isinstance(item, dict) and isinstance(proj := item.get("projection"), dict)
                    and "pending" in proj
                    and (run := record.text(item, "run_id")) and run == proj.get("run_id")
                    and boot == proj.get("boot")
                    and _pending_spec(item, proj, row, run, boot)):
                yield run, boot, item["slot_started_at"]


def _grant_matches(db, pending_keys, first_by_slot):
    startups, pending_grants = {}, {}
    key_list = list(pending_keys | first_by_slot.keys())
    for i in range(0, len(key_list), _GRANT_BATCH):
        chunk = key_list[i:i + _GRANT_BATCH]
        marks = ", ".join("(?, ?, ?)" for _ in chunk)
        rows = db.execute(
            "SELECT rowid, run_id, at, queue_since, incoming_boot, slot_boot AS boot, "
            "slot_started_at, peak_mb, trial_peak_mb, startup_mb, starters "
            "FROM memory_comparisons WHERE admitted=1 "
            f"AND (run_id, slot_boot, slot_started_at) IN (VALUES {marks})",
            [value for key in chunk for value in key])
        for row in rows:
            slot_key = row["run_id"], row["boot"], row["slot_started_at"]
            # Startup has no grant ID. Even a damaged grant outside the report
            # window makes a repeated slot ambiguous for incoming and pending polls.
            startups[slot_key] = None if slot_key in startups else first_by_slot.get(slot_key)
            if slot_key in pending_keys and (proj := _grant_projection(row, *slot_key)):
                pending_grants[row["rowid"], *slot_key] = proj
    return startups, pending_grants


def _sample_keys(rows, details, by_key):
    return {key: by_key[key] for row, (_, _, items) in zip(rows, details) if (boot := row["boot"]) and items
            for item in items if isinstance(item, dict) and type(item.get("cutoff_ns")) is int
            and isinstance(proj := item.get("projection"), dict) and "pending" not in proj
            and (run := record.text(item, "run_id")) and run == proj.get("run_id") and boot == proj.get("boot")
            and type(stamp := proj.get("launched_ns")) is int and type(observed := proj.get("observed_ns")) is int
            and (key := (run, boot, stamp, observed)) in by_key}


def _starters(row, items, launches, pending_grants, by_key, launch_readings, window):
    if items is not None:
        at = row["at"]
        lower, upper = launch_memory._ns(at - window), launch_memory._ns(at)
        return [_starter(item, launches, pending_grants, by_key, launch_readings, row, lower, upper) for item in items]


def _compare(rows, details, launches, pending_grants, by_key, launch_readings, window):
    grants = {}
    samples = defaultdict(lambda: (deque(), deque()))
    # Work backwards. Polls at the same instant are never evidence for one another.
    for at, group in groupby(zip(reversed(rows), reversed(details)), lambda pair: pair[0]["at"]):
        polls = list(group)
        for row, (kind, estimate, items) in polls:
            row["startup"] = row["growth"] = None
            if kind:
                row[kind] = _incoming(row, kind, estimate, grants, launches[kind])
            row["starters"] = _starters(row, items, launches, pending_grants, by_key, launch_readings, window)
            times, lows = samples[row["boot"]]
            while times and times[0] > at + window:
                times.popleft()
            while lows and lows[0][0] > at + window:
                lows.popleft()
            row["sample_count"] = len(times)
            row["min_headroom_mb"] = lows[0][1] if lows else None

        for row, (kind, _, _) in polls:
            if row["admitted"] == 1 and (key := _episode(row)):
                grants[key] = None if key in grants or kind is None else (kind, row)
            boot = row["boot"]
            free, reserve = row["free_mb"], row["min_free_mb"]
            if boot and all(record.finite_number(mb) and mb >= 0 for mb in (free, reserve)):
                times, lows = samples[boot]
                times.append(at)
                # A lower reading closer to the decision outlasts every higher one it replaces.
                margin = free - reserve
                while lows and lows[-1][1] >= margin:
                    lows.pop()
                lows.append((at, margin))


def _decode(raw):
    # One damaged TEXT value would otherwise stop the cursor at that decision.
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return ""  # Only SQL NULL in startup_mb denotes a live fallback.


def evaluate(since):
    """Compare recorded prices with final measurements. Neither a delayed launch nor
    sampled headroom tells us whether a held worker could have started safely.
    """
    from . import gate
    if not record.finite_number(since):
        return []
    try:
        with closing(history._connect(readonly=True)) as db:
            db.execute("BEGIN")
            db.row_factory = sqlite3.Row
            db.text_factory = _decode
            polls = db.execute("SELECT rowid, * FROM memory_comparisons WHERE at BETWEEN ? AND ? "
                               "AND at > 0 ORDER BY at, rowid", (float(since), time.time()))
            rows = [dict(row) for row in polls]
            if not rows:
                return []
            details = []
            for row in rows:
                row["boot"] = _boot(row)
                details.append(_detail(row))
            keys = set(_pending_keys(rows, details))
            slots = [slot for _, _, slot in keys]
            first_by_slot, by_key = launch_memory.completed(db, min([since - gate.STARTING, *slots]))
            startups, pending_grants = _grant_matches(db, keys, first_by_slot)
            # Never filter out an earlier conflicting link for the same grant_id before grouping.
            retries = launch_memory.completed_retries(db, float("-inf"), by_key)
            launch_readings = _index_samples(launch_samples.completed(db, _sample_keys(rows, details, by_key)), by_key)
    except (OSError, sqlite3.Error):
        return []
    _compare(rows, details, {"startup": startups, "growth": retries},
             pending_grants, by_key, launch_readings, gate.STARTING)
    for row in rows:
        del row["rowid"]
    return rows
