"""The run loop launches one worker at a time and owns history.Sampler in another thread.
They share one immutable observation. A fork inherits the memory, but owns no launch yet.
"""

from collections import namedtuple
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from typing import NamedTuple

from . import config, host, launch_marker, launch_samples, record


NS_PER_SECOND = 1_000_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS launch_memory (
    run_id TEXT,
    boot TEXT,
    slot_started_at REAL,
    launched_ns INTEGER,
    observed_ns INTEGER,
    role TEXT,
    first INTEGER,
    baseline_mb REAL,
    peak_mb REAL,
    growth_mb REAL AS (MAX(0, peak_mb - baseline_mb)),
    PRIMARY KEY (launched_ns, run_id, boot, observed_ns)
) WITHOUT ROWID
"""

# Older samplers still insert positional values into launch_memory.
_RETRIES = """
CREATE TABLE IF NOT EXISTS retry_launches (
    run_id TEXT, boot TEXT, slot_started_at REAL NOT NULL,
    launched_ns INTEGER, observed_ns INTEGER,
    grant_id INTEGER NOT NULL, queue_since REAL,
    PRIMARY KEY (launched_ns, run_id, boot, observed_ns)
) WITHOUT ROWID
"""


def _ns(seconds, *, round_up=False):
    # Scaling epoch seconds as a float loses low bits of the launch stamp. Round inward
    # only after exact scaling so both ends of the interval stay inclusive.
    num, den = seconds.as_integer_ratio()
    return (num * NS_PER_SECOND + (den - 1 if round_up else 0)) // den


def _measured(baseline, peak):
    # SQLite arithmetic can turn a malformed baseline into a plausible increase.
    return record.finite_number(baseline) and baseline > 0 and record.finite_number(peak) and peak > 0


def _valid_launch(state, launched, since, until):
    if not isinstance(state, dict):
        return None
    run_id = record.text(state, "run_id")
    boot = record.process_boot(state)
    slot, role = state.get("slot_started_at"), state.get("step")
    step_at = state.get("step_at", slot)
    if (run_id and boot and role in ("executor", "reviewer")
            and type(launched) is int and launched > 0
            and record.finite_number(slot) and slot > 0
            and record.finite_number(step_at) and step_at > 0
            and record.finite_number(since) and record.finite_number(until)
            and _ns(max(slot, step_at, since), round_up=True) <= launched <= _ns(until)):
        return run_id, boot, slot, role


def _key(run_id, boot, launched, observed):
    return dict(run_id=run_id, boot=boot, launched_ns=launched, observed_ns=observed)


def current(db, state, launched, since, until, inode=None, cutoff_ns=None):
    """The unique local launch identified by a sample or a verified live marker."""
    checked = _valid_launch(state, launched, since, until)
    if not checked:
        return None
    run_id, boot, slot, role = checked

    # A newer marker can invalidate the only sample even when the stamp is identical.
    marker, live = _marker(state, run_id, (inode, launched), cutoff_ns)
    if marker is launch_marker.CONFLICT:
        return None

    # A verified marker can predate the first sample. Check before querying the table,
    # since a sampler can create it between a failed query and a later schema check.
    rows = []
    if not live or db.execute("SELECT 1 FROM sqlite_master WHERE name='launch_memory' COLLATE NOCASE").fetchone():
        # Include the marker's exact key even if its stored role or slot disagrees.
        rows = db.execute(
            "SELECT observed_ns, first, baseline_mb, peak_mb, slot_started_at, role FROM launch_memory "
            "WHERE launched_ns=? AND run_id=? AND boot=? AND ((slot_started_at=? AND role=?) OR observed_ns=?) LIMIT 2",
            (launched, run_id, boot, slot, role, marker[1] if marker else None)).fetchall()
    if len(rows) > 1:
        return None
    if not rows:
        if live:
            return marker[0], _key(run_id, boot, launched, marker[1])
        return None
    observed, first, baseline, peak, saved_slot, saved_role = rows[0]
    if (saved_slot == slot and saved_role == role
            and type(observed) is int and observed >= 0 and (cutoff_ns is None or observed <= cutoff_ns)
            and first in (0, 1) and _measured(baseline, peak)):
        if marker is None or marker == (first, observed):
            return first, _key(run_id, boot, launched, observed)


def _current_stamp(owner):
    from . import worker
    return owner.stamp((owner.run_dir / worker.LAUNCHED).lstat())


def _marker(state, run_id, stamp, cutoff_ns):
    """Keep the identity read even if the marker stops being live during the recheck.
    It can still contradict a sample, but can no longer stand in for one."""
    pid = state.get("pid")
    if not (type(pid) is int and pid > 0 and type(stamp[0]) is int and stamp[0] >= 0
            and type(cutoff_ns) is int and cutoff_ns >= 0):
        return None, False
    found = None
    with suppress(Exception):
        owner = identity(run_id, pid, state)
        if not owner:
            return None, False
        live = _current_stamp(owner)
        if live == stamp:
            found = launch_marker.read(owner, stamp)
            if found is None:
                return None, False
            matched = found is not launch_marker.CONFLICT
            valid = matched and found[1] <= cutoff_ns and identity(run_id, pid, state) == owner
            live = _current_stamp(owner)
            if live == stamp and valid:
                return found, True
            # Only a matching digest ties the marker to the original stamp across a change.
            if live and live[1] != stamp[1]:
                return (found if matched else None), False
        if live and live[1] == stamp[1]:
            return launch_marker.CONFLICT, False
    return found, False


def published(state, stamp, cutoff_ns, since, until):
    """The first-worker flag and exact observation key from a live launch marker, if valid."""
    if isinstance(stamp, tuple) and len(stamp) == 2 and (checked := _valid_launch(state, stamp[1], since, until)):
        run_id, boot, _, _ = checked
        marker, live = _marker(state, run_id, stamp, cutoff_ns)
        if live:
            return marker[0], _key(run_id, boot, stamp[1], marker[1])


_LAUNCH_RANGE = (
    "launched_ns BETWEEN ? AND ? "
    "AND typeof(launched_ns)='integer' AND typeof(observed_ns)='integer' AND observed_ns >= 0 "
    "AND role IN ('executor', 'reviewer') AND first IN (0, 1)")
_ENCODINGS = {b"a": "utf-8", b"a\0": "utf-16-le", b"\0a": "utf-16-be"}
_MAX_INT64 = 2**63 - 1
_PEAK_BATCH = 200
_NUM = "CASE WHEN typeof({0}) IN ('integer','real') THEN {0} END"
_INT = "CASE WHEN typeof({0})='integer' THEN {0} END"
_PEAK_COLS = ", ".join((
    "CAST('a' AS BLOB)", "CAST(run_id AS BLOB)", "CAST(boot AS BLOB)", "CAST(role AS BLOB)",
    _NUM.format("slot_started_at"), _INT.format("launched_ns"), _INT.format("observed_ns"),
    _INT.format("first"), _NUM.format("baseline_mb"), _NUM.format("peak_mb")))
_PEAK_PADDING = ", ".join(["NULL"] * 8)

LaunchPeak = namedtuple("LaunchPeak", "run_id boot slot_started_at launched_ns observed_ns role first peak_mb")


class PeakQuery(dict):
    """Observed starter launch keys filled during `history.peaks_so_far`."""
    def __init__(self, queries, cutoff_ns=None):
        super().__init__()
        self.queries, self.cutoff_ns = queries, cutoff_ns


def peak_query(starters, cutoff_ns=None):
    """Build a bounded lookup for observed `(index, state, launched_ns)` starters, or None."""
    if cutoff_ns is not None and not (type(cutoff_ns) is int and cutoff_ns >= 0):
        return None
    queries = []
    for index, state, launched in starters:
        if not isinstance(state, dict):
            continue
        run_id, boot = record.text(state, "run_id"), record.process_boot(state)
        slot, role = state.get("slot_started_at"), state.get("step")
        if not (run_id and boot and role in ("executor", "reviewer")
                and type(launched) is int and 0 < launched <= _MAX_INT64
                and record.finite_number(slot) and slot > 0):
            continue
        try:
            run_id.encode("utf-8"), boot.encode("utf-8")
        except UnicodeEncodeError:
            continue
        queries.append((index, launched, run_id, boot, slot, role))
    return PeakQuery(tuple(queries), cutoff_ns) if queries else None


def _peaks_sql(keys):
    marks = ", ".join("(?, ?, ?)" for _ in keys)
    return (f"SELECT 1, {_PEAK_COLS} FROM launch_memory "
            f"WHERE (launched_ns, run_id, boot) IN (VALUES {marks}) "
            "AND typeof(run_id)='text' AND typeof(boot)='text' AND typeof(role)='text'",
            [value for key in keys for value in key])


def _collect_peaks(rows, wanted, cutoff_ns, query):
    found, ambiguous = {}, object()
    for probe, run, boot, role, slot, launched, observed, first, baseline, peak in rows:
        if not (encoding := _ENCODINGS.get(probe)):
            continue
        try:
            run, boot, role = run.decode(encoding), boot.decode(encoding), role.decode(encoding)
        except (AttributeError, UnicodeDecodeError):
            continue
        match_key = launched, run, boot, slot, role
        if not (record.finite_number(slot) and type(launched) is int and match_key in wanted):
            continue
        # Any second or malformed row for the same launch makes it ambiguous, matching `current`.
        if (match_key not in found and type(observed) is int and observed >= 0
                and (cutoff_ns is None or observed <= cutoff_ns)
                and type(first) is int and first in (0, 1) and _measured(baseline, peak)):
            found[match_key] = LaunchPeak(run, boot, slot, launched, observed, role, first, peak)
        else:
            found[match_key] = ambiguous
    for match_key, snap in found.items():
        if snap is not ambiguous:
            for index in wanted[match_key]:
                query[index] = snap


def load_peaks(db, run_sql, run_params, query):
    """Fetch `run_sql` and matching launch peaks in one indexed query; None falls back to `run_sql`."""
    if not isinstance(query, PeakQuery):
        return None
    query.clear()
    cutoff_ns = query.cutoff_ns
    if not query.queries or (cutoff_ns is not None and not (type(cutoff_ns) is int and cutoff_ns >= 0)):
        return None
    wanted, keys = {}, {}
    try:
        for index, launched, run_id, boot, slot, role in query.queries:
            wanted.setdefault((launched, run_id, boot, slot, role), []).append(index)
            keys.setdefault((launched, run_id, boot), None)
        key_list = list(keys)
        chunks = [key_list[i:i + _PEAK_BATCH] for i in range(0, len(key_list), _PEAK_BATCH)]
        if len(chunks) == 1 and len(run_params) + 3 * len(chunks[0]) <= 999:
            launch_sql, launch_params = _peaks_sql(chunks[0])
            rows = db.execute(f"SELECT 0, run_id, peak_rss_mb, {_PEAK_PADDING} FROM ({run_sql}) "
                              f"UNION ALL {launch_sql}", [*run_params, *launch_params]).fetchall()
            _collect_peaks((row[1:] for row in rows if row[0] == 1), wanted, cutoff_ns, query)
            return {row[1]: row[2] for row in rows if row[0] == 0}
        db.execute("BEGIN")
        peaks = dict(db.execute(run_sql, run_params))
        launch_rows = []
        with suppress(sqlite3.Error, TypeError, ValueError, OverflowError, UnicodeError):
            for chunk in chunks:
                launch_sql, launch_params = _peaks_sql(chunk)
                launch_rows.extend(row[1:] for row in db.execute(launch_sql, launch_params).fetchall())
            _collect_peaks(launch_rows, wanted, cutoff_ns, query)
        return peaks
    except (sqlite3.Error, TypeError, ValueError, OverflowError, UnicodeError):
        return None


def matched_peak(snapshot, state, first, key):
    """The captured launch peak when `snapshot` matches this exact launch, else None."""
    if (isinstance(snapshot, LaunchPeak)
            and record.finite_number(snapshot.peak_mb) and snapshot.peak_mb > 0
            and record.finite_number(snapshot.slot_started_at) and snapshot.slot_started_at > 0
            and type(snapshot.launched_ns) is int and snapshot.launched_ns > 0
            and type(snapshot.observed_ns) is int and snapshot.observed_ns >= 0
            and type(snapshot.first) is int and snapshot.first in (0, 1) and snapshot.first == first
            and snapshot.run_id == key["run_id"] and snapshot.boot == key["boot"]
            and snapshot.slot_started_at == state.get("slot_started_at")
            and snapshot.launched_ns == key["launched_ns"] and snapshot.observed_ns == key["observed_ns"]
            and snapshot.role == state.get("step")):
        return snapshot.peak_mb
    return None


def readings(db, since, until, runs):
    """Yield measured starts and increases in primary key order, including tied launch stamps."""
    rows = db.execute(
        "SELECT run_id, boot, launched_ns, slot_started_at, first, baseline_mb, peak_mb, growth_mb "
        f"FROM launch_memory WHERE {_LAUNCH_RANGE} ORDER BY launched_ns, run_id, boot, observed_ns",
        (_ns(since, round_up=True), _ns(until)))
    for run_id, boot, launched, slot, first, baseline, peak, growth in rows:
        if run_id not in runs or not isinstance(boot, str) or not boot.strip():
            continue
        repo, finished = runs[run_id]
        if not (record.finite_number(slot) and _ns(slot, round_up=True) <= launched <= _ns(finished)):
            continue
        if not _measured(baseline, peak):
            continue
        if first:
            yield repo, first, peak
        elif record.finite_number(growth) and growth >= 0:
            yield repo, first, growth


def completed(db, since):
    """Final measurements by unique first worker in a slot and by exact launch key."""
    now = time.time()
    if not record.finite_number(since) or not record.finite_number(now):
        return {}, {}
    lower = max(1, _ns(since, round_up=True))
    upper = min(2**63 - 1, _ns(now))
    if lower > upper:
        return {}, {}

    # Peaks grow in place. Only a finish in the very same snapshot makes one final.
    # Decode names per row so damaged TEXT can't stop the cursor. The bytes of 'a'
    # give the store's encoding without a separate query or changing db.text_factory.
    try:
        rows = db.execute(
            "SELECT CAST('a' AS BLOB), CAST(run_id AS BLOB), CAST(boot AS BLOB), CAST(role AS BLOB), "
            "launched_ns, observed_ns, first, slot_started_at, finished_at, baseline_mb, peak_mb, growth_mb "
            f"FROM launch_memory JOIN runs USING (run_id) WHERE {_LAUNCH_RANGE} "
            f"AND final_state IN ({','.join('?' * len(record.ENDED))}) "
            "AND started_at > 0 AND slot_started_at BETWEEN started_at AND finished_at AND finished_at <= ? "
            "AND typeof(run_id)='text' AND typeof(boot)='text' "
            "AND typeof(baseline_mb) IN ('integer','real') AND typeof(peak_mb) IN ('integer','real') "
            "AND typeof(growth_mb) IN ('integer','real')",
            (lower, upper, *record.ENDED, float(now)))
    except sqlite3.OperationalError:    # older stores may lack either table
        return {}, {}

    first_by_slot, by_key = {}, {}
    for probe, run, boot, role, launched, observed, first, slot, finished, baseline, peak, growth in rows:
        encoding = _ENCODINGS[probe]
        try:
            run, boot, role = run.decode(encoding), boot.decode(encoding), role.decode(encoding)
        except UnicodeDecodeError:
            continue
        if not (run.strip() and boot.strip() and _ns(slot, round_up=True) <= launched <= _ns(finished)
                and _measured(baseline, peak) and record.finite_number(growth) and growth >= 0):
            continue
        reading = dict(run_id=run, boot=boot, launched_ns=launched, observed_ns=observed,
                       role=role, first=first, slot_started_at=slot, finished_at=finished,
                       peak_mb=peak, growth_mb=growth)
        by_key[run, boot, launched, observed] = reading
        if first:
            key = run, boot, slot
            first_by_slot[key] = None if key in first_by_slot else reading
    return {key: value for key, value in first_by_slot.items() if value is not None}, by_key


def completed_retries(db, since, by_key):
    """Resolve unique grant links against the same snapshot's completed measurements."""
    retries = {}
    with suppress(sqlite3.Error):
        rows = db.execute(
            "SELECT run_id, boot, slot_started_at, launched_ns, observed_ns, grant_id, queue_since "
            "FROM retry_launches WHERE slot_started_at >= ? GROUP BY grant_id HAVING COUNT(*)=1",
            (float(since),))
        for run, boot, slot, launched, observed, grant_id, queued_at in rows:
            if type(launched) is not int or type(observed) is not int:
                continue
            launch = by_key.get((run, boot, launched, observed))
            if launch and not launch["first"] and launch["slot_started_at"] == slot:
                retries[run, boot, slot, grant_id, queued_at] = launch
    return retries


class Identity(NamedTuple):
    run_dir: Path
    pid: int
    boot: str
    ticks: int
    step: str
    slot_started_at: float
    step_at: float
    unit: Path
    unit_inode: int

    def scope(self):
        return self.run_dir, self.pid, self.boot, self.ticks, self.unit, self.unit_inode

    def measure(self):
        mb = host.held_mb(self.unit, swap=True)
        sampled_ns = time.monotonic_ns()    # before the identity recheck and any wait for history's writer
        if record.finite_number(mb) and mb > 0 and identity(self.run_dir.name, self.pid) == self:
            return mb, sampled_ns
        return None, None

    def stamp(self, launched):
        # The stamp names no step. One from before step_at is the previous step's worker.
        if stat.S_ISREG(launched.st_mode) and launched.st_mtime >= max(self.slot_started_at, self.step_at):
            return launched.st_ino, launched.st_mtime_ns


@dataclass(frozen=True, slots=True)
class Observation:
    identity: Identity
    stamp: tuple[int, int]
    mb: float
    first: bool
    retry_grant: tuple[int, float | None] | None
    # Two touches of the same stamp may have the same filesystem timestamp.
    observed_ns: int = field(default_factory=time.monotonic_ns)

    def matches(self, owner, stamp):
        # A retry clears _current before touching the stamp, even if its mtime won't change.
        return self is _current and self.identity == owner and self.stamp == stamp

    def keep(self, db, mb, sampled_ns, since):
        owner = self.identity
        key = owner.run_dir.name, owner.boot, owner.slot_started_at, self.stamp[1], self.observed_ns
        cutoff = (int(since * NS_PER_SECOND),)
        db.execute(SCHEMA)
        db.execute("INSERT INTO launch_memory VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT(launched_ns, run_id, boot, observed_ns) "
                   "DO UPDATE SET peak_mb=excluded.peak_mb WHERE excluded.peak_mb > peak_mb",
                   (*key, owner.step, self.first, self.mb, mb))
        db.execute("DELETE FROM launch_memory WHERE launched_ns < ?", cutoff)
        db.execute(_RETRIES)
        if self.retry_grant:
            db.execute("INSERT OR IGNORE INTO retry_launches VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (*key, *self.retry_grant))
        db.execute("DELETE FROM retry_launches WHERE launched_ns < ?", cutoff)
        # Even a transaction-wide rollback of optional samples must leave the peak and grant intact.
        db.commit()
        launch_samples.keep(db, self, sampled_ns, mb, cutoff)


_current = None
_last_attempt = None, None, None, None
_last_scope = None
_grant = None


def clear_launch():
    """Only the process and scope continue across a slot release, even if its timestamp repeats."""
    global _current, _grant
    _current = _grant = None
    launch_marker.clear()


def granted(decision, rowid, queued_at):
    """Only the next attempt can use this grant, in the same process and scope."""
    global _grant
    # A clock correction can repeat a slot timestamp. Keep the exact poll and
    # its queue episode too, since SQLite can reuse a deleted rowid.
    _grant = (decision.run_id, decision.slot_boot, decision.slot_started_at, _last_scope), (rowid, queued_at)


def snapshot():
    current = _current
    if current and current.identity.pid == os.getpid():
        return current


def _receipt(run_dir):
    return json.loads(host._read_regular(run_dir / "run.json", None, os.O_NOFOLLOW, "utf-8") or "{}")


def _scope(run_id, pid, state):
    # Here because these import history, which samples the same unit.
    from . import orch, turns
    if not (isinstance(run_id, str) and run_id and Path(run_id).name == run_id and run_id not in (".", "..")
            and isinstance(state, dict) and state.get("run_id") == run_id
            and type(pid) is int and type(state.get("pid")) is int and state.get("pid") == pid
            and not state.get("run_depth", 0)):
        return None
    run_dir = config.RUNS / run_id
    birth, saved = host.process_identity(pid), state.get("process_identity")
    if not (isinstance(birth, dict) and isinstance(saved, dict)):
        return None
    boot, ticks = birth.get("boot"), birth.get("ticks")
    if (not (isinstance(boot, str) and boot.strip() and type(ticks) is int)
            or saved.get("boot") != boot or type(saved.get("ticks")) is not int or saved["ticks"] != ticks):
        return None
    cgroup = host.process_cgroup(pid)
    if not host._usable_cgroup(cgroup):
        return None
    unit = host.cgroup_path(cgroup)
    if (unit.parent != orch.run_slice_cgroup() or unit.name not in turns._scope_units(state.get("scope"))
            or not re.fullmatch(rf"agentkit-run-{re.escape(run_id)}(-\d+)?\.(scope|service)", unit.name)):
        return None
    info = unit.lstat()
    if stat.S_ISDIR(info.st_mode):
        return run_dir, pid, boot, ticks, unit, info.st_ino


def identity(run_id, pid, state=None):
    from . import gate
    if state is None:
        state = _receipt(config.RUNS / run_id)
    step, slot, since = state.get("step"), state.get("slot_started_at"), state.get("step_at")
    if (step not in ("executor", "reviewer") or gate.slot_place(state) != "holding"
            or not record.finite_number(slot) or not record.finite_number(since)):
        return None
    if scope := _scope(run_id, pid, state):
        run_dir, pid, boot, ticks, unit, inode = scope
        return Identity(run_dir, pid, boot, ticks, step, slot, since, unit, inode)


def continuing(state):
    """Whether `state` continues the local run process and memory scope that last launched here."""
    prior = _last_scope
    if prior is None or not isinstance(state, dict):
        return False
    run_id, pid = state.get("run_id"), os.getpid()
    if not (isinstance(run_id, str) and run_id and type(state.get("pid")) is int
            and state.get("pid") == pid and prior[:2] == (config.RUNS / run_id, pid)):
        return False
    with suppress(Exception):
        return _scope(run_id, pid, state) == prior
    return False


def _baseline(path, role):
    global _last_attempt, _last_scope
    run_dir, pid = path.parent, os.getpid()
    # Count even an unmeasurable launch. If its receipt is unreadable, its time can still
    # place it in the next attempt's slot after a lost stamp.
    previous, prior_slot, at, attempt_scope = _last_attempt
    prior_scope = _last_scope
    key, now = (run_dir, pid), time.time()
    _last_attempt = key, None, now, None
    prior = None
    with suppress(FileNotFoundError):
        prior = path.lstat()
    state = _receipt(run_dir)
    slot = state.get("slot_started_at")
    owner = mb = None
    if role is not None and state.get("step") == role and run_dir.parent == config.RUNS:
        with suppress(Exception):
            owner = identity(run_dir.name, pid, state)
            if owner and max(slot, owner.step_at) <= now:
                mb, _ = owner.measure()
    scope = owner.scope() if owner else None
    if scope:
        # A retry that gives up its slot during backoff returns to the same process and scope.
        _last_scope = scope
        _last_attempt = key, None, now, scope
    # A measured launch already confirmed its slot. A single stale receipt on any
    # other attempt mustn't make the next worker look like the first.
    if record.finite_number(slot) and (mb or _receipt(run_dir).get("slot_started_at") == slot):
        _last_attempt = key, slot, now, scope
    if not mb:
        return None
    same_slot = previous == key and attempt_scope in (None, scope) and (
        prior_slot == slot if prior_slot is not None else at >= slot)
    first = not (prior_scope == scope or same_slot
                 or prior and stat.S_ISREG(prior.st_mode) and prior.st_mtime >= slot)
    return owner, mb, first


def launch(run_dir, role):
    """Touch the usual stamp only after measuring, so admission gets its full startup window."""
    global _current
    grant = _grant
    clear_launch()    # even a worker with no readable receipt consumes the grant
    if not run_dir:
        return
    from . import worker
    path = Path(run_dir, worker.LAUNCHED)
    baseline = None
    with suppress(Exception):
        baseline = _baseline(path, role)
    path.touch()
    if baseline:
        owner, mb, first = baseline
        with suppress(Exception):
            if launched := owner.stamp(path.lstat()):
                key = owner.run_dir.name, owner.boot, owner.slot_started_at, owner.scope()
                retry = grant[1] if grant and grant[0] == key else None
                _current = Observation(owner, launched, mb, first, retry)
                launch_marker.publish(_current)
