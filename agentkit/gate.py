"""Run admission, check commands and the host-wide heavy-suite turn."""

import copy
import errno
import fcntl
import functools
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter, deque, namedtuple
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from fractions import Fraction
from pathlib import Path

from . import (alike_tests, behind, check_activity, config, cores, delivery_latency, gitcall,
               handback, helper, history, host, idle_cpu, launch_memory, look, machines, orch, stuck)
from . import machine_setup, memory_comparison, pair_clock, suite_times, terminal, transitions, turns
from . import update
from . import verification_admission, versions
from . import waiter
from . import watch
from . import worker
from . import land as landing
from . import record as run_record

_GATE_HELD = threading.local()     # the gate turn this thread holds now, if any
# This claim's gate and what its relief is judged by: places ahead, CPUs, a launch or a cheap probe.
_REFUSAL = threading.local()
_CPU_RETRY_ENV = "AK_SLOT_CPU_DEADLINE"  # a front pickup's wait, named as the code it moves from wrote it


try:
    SLOT_POLL = float(os.environ.get("AK_SLOT_POLL", "30"))
except ValueError:
    SLOT_POLL = 30
STARTING = 6 * SLOT_POLL    # seconds past launching a worker that a run counts what it may grow by


GATE_POLL = 15      # seconds between a waiting gate's tries for a turn; each rewrites its log line
GATE_WAIT = "waiting for test capacity"
# Seconds after which a piece that has a turn asks for no free core at its next look.  The turn's
# cores were counted as it was taken (`_more`); a look since counts whatever anyone on the host has
# ready, and in the night of 26 December 2026 found no core free 160 times of 173: 11 turns were
# held and 6 ran a piece.
CORE_WAIT = 30


class _Estimate(int):
    """MiB nobody measured of the suite they price: its turns reserve no live room (`_held_cost`)."""


HEAVY_CPUS = 0.7      # initial measured estimates; a repository's pieces may cost more
HEAVY_MEM_MB = _Estimate(410)
LEAST_PIECE = 5 * 60  # least seconds of work in a piece cut for turns yet to free: each adds about 20
SUITE_BUSY = 75       # sysexits' EX_TEMPFAIL: a heavy suite's own host-wide lock is another copy's
ASKING = "ak-asks-the-suite-helper"    # a suite's late question to it, which nothing joins
OUT_OF_MEMORY = "ran out of memory"   # `run_suite(pieces=)`: no exit tells it (`_SuiteMeasure.starved`)
SHORTENED = "red whole, its tests passed in a shorter go"     # there too: it never passed (`owed`)
NEEDS_BEFORE = "its failed tests passed run alone: the failure needs the tests that ran before them"
PASSED_ALONE = "an earlier go's failed tests passed run alone"
WHOLE_AGAIN = 3       # whole goes of a red piece whose failed tests each passed alone once, before
                      # a line searches its members for the culprit with whole checks (`goes`)
PASSED_WITH_UNRUN = "its failed and unrun tests passed without the rest"
CHOSEN_RUNS = 20      # recent local samples of each chosen group cost
QUIET_RUNS = 20       # a suite's pace: the longest any of its last runs went without output;
QUIET_TIMES = 3       # three times that stops it, room for a slower host than those runs had,
QUIET_FLOOR = 5 * 60  # and never under five minutes, however chatty the suite


@contextmanager
def slot_lock(run_dir=None):
    """One atomic count-and-claim across seats, processes and job threads.

    With `run_dir`, that run's receipt lock too, taken under this one as every version takes it,
    and waited for holding neither: a run holds its own through its checkout (`run.run_slot`), and
    a rival waiting there under this lock held every launch; waiting for this one holding the
    receipt deadlocks a version that takes this one first."""
    config.RUNS.mkdir(parents=True, exist_ok=True)
    while True:
        if run_dir:
            with run_record.recovery_lock(run_dir):
                pass
        with ExitStack() as held:
            fcntl.flock(held.enter_context((config.RUNS / ".slots.lock").open("a")), fcntl.LOCK_EX)
            try:
                if run_dir:
                    held.enter_context(run_record.recovery_lock(run_dir, wait=False))
            except BlockingIOError:     # taken again since it was free: wait for it again
                continue
            yield
            return


# Isolated snapshot of one ordinary head-of-queue admission check, delivered best-effort to
# `observe_admission` after `admission()` releases the slot lock so alternate memory prices
# replay against the same readings and non-memory gates without rereads or side effects.
StartingHolder = namedtuple(
    "StartingHolder",
    "state launched_ns measured_mb remaining_mb inode cutoff_ns launch_peak",
    defaults=(...,))
AdmissionDecision = namedtuple(
    "AdmissionDecision",
    "prices global_peak state run_id queue_since at admitted peak starting free_mb min_free_mb starters admits "
    "slot_started_at slot_boot", defaults=(None, None))


class _LaunchTime(float):
    """Keep the exact launch stamp from the same stat used for the live age check."""
    def __new__(cls, at, ns, inode=None):
        value = super().__new__(cls, at)
        value.inode, value.ns = inode, ns
        return value


# Both reserve live room indefinitely, but only a known absence can use the trial grant.
_NO_LAUNCH = _LaunchTime(math.inf, None)
_UNKNOWN_LAUNCH = _LaunchTime(math.inf, ...)


def _replayer(readings, minimum, load_max, frozen, cpu_exempt, task_blocked):
    def admits(peak, starting):
        reason, _ = _wait_reason(readings, minimum, load_max, peak, frozen, starting)
        if not (reason or cpu_exempt):
            reason, _ = _starved_reason(readings)
        if not reason:
            reason, _ = _overlap_reason(readings, minimum, peak, starting)
        return reason is None and not task_blocked
    return admits


_OBSERVE = threading.local()    # per-thread admission observation frame, capture and callback guard
_REENTRANT, _FAILED = object(), object()
observe_admission = memory_comparison.observe


def _active_capture():
    return capture if isinstance(capture := getattr(_OBSERVE, "capture", None), dict) else None


def _copy_for_observe(value):
    try:
        return copy.deepcopy(value)
    except Exception:
        if _active_capture() is not None:
            _OBSERVE.capture = _REENTRANT
        return _FAILED


@contextmanager
def admission(run_dir=None):
    """`slot_lock` for a check (`claim_slot`), the records it counts read first with the lock free,
    so under it only those changed since are parsed again (`run_record.unended`): a host keeps
    a run's folder 30 days, and parsing 6,373 records held the lock 4.75 s (13 Nov 2026)."""
    run_record.prewarm_unended()
    observer = observe_admission
    prev_frame, prev_capture = getattr(_OBSERVE, "frame", None), getattr(_OBSERVE, "capture", None)
    frame = ([] if observer is not None and prev_frame is None
             and prev_capture is None and not getattr(_OBSERVE, "in_callback", False) else None)
    _OBSERVE.frame, _OBSERVE.capture, completed = frame, None, False
    try:
        with slot_lock(run_dir):
            yield
            completed = True
    finally:
        _OBSERVE.frame, _OBSERVE.capture = prev_frame, prev_capture
    if completed and frame:
        refusal, _OBSERVE.in_callback = dict(_REFUSAL.__dict__), True
        try:
            for decision in frame:
                with suppress(Exception):
                    observer(decision)
        finally:
            _OBSERVE.in_callback = False
            _REFUSAL.__dict__.clear()
            _REFUSAL.__dict__.update(refusal)


def _explicit_priority(state, wait):
    return bool(state.get("first") or "land" in wait or "fix" in wait)


def slot_order(state):
    # A green member only needs delivery before the target moves.
    # Finished work precedes fresh launches without joining the first element's gate bypass:
    # a later round, and an orchestrator's own PR once its review has started (`run.preflight`).
    # A held install's fix (`update.first_place`) is admitted as `--first` is.
    wait = state.get("waiting_on") or {}
    return (not (_explicit_priority(state, wait) or update.first_place(state)),
            not landing.green_delivery(wait),
            not (state.get("round_summaries") or state.get("own_pr")),
            transitions.first_queued(state),
            state.get("run_id") or "")


def _seat_paused_at(record):
    """Display-only pause edge; an unavailable reader leaves it unknown without disturbing admission."""
    try:
        edge = config.seat_paused_at(record)
        # Zero is a readable seat with no edge yet. None means we couldn't tell.
        return 0 if edge is None and "seat_paused_at" not in record else edge
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return None


@functools.cache
def _slot_boot():
    return pair_clock.now().boot


def _slot_stamp():
    # A process can't span boots. Only an injected clock can change boot between polls.
    if pair_clock.NOW in os.environ:
        return pair_clock.now()
    return pair_clock.Stamp(float(time.time()), time.clock_gettime(time.CLOCK_BOOTTIME), _slot_boot())


def _play_stamp(read, *args, observed=None):
    try:
        stamp = read(*args)
        if (isinstance(stamp, pair_clock.Stamp) and stamp.boot.strip()
                and 0 < stamp.wall < math.inf and 0 <= stamp.since < math.inf
                and (not observed or stamp.boot != observed.boot or stamp.since <= observed.since)):
            return stamp
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        pass


def _slot_sessions(waiting):
    # A rename may flatten the next alias while we read the first. Check the endpoints
    # afresh even if every launch name originally pointed to itself.
    current = {name: name for state in waiting if (name := transitions.launched_name(state))}
    for step in range(config.RENAME_HOPS + 1):
        resolved, records = {}, {}
        with look.aside(), look.one_look():
            for name in dict.fromkeys(current.values()):
                try:
                    current_name, record = config.followed_session(name)
                    resolved[name] = current_name
                    records[current_name] = record
                except gitcall.Stopped:
                    raise
                except (config.Error, OSError):
                    resolved[name] = None
        updated = {old: resolved[name] or old for old, name in current.items()}
        if step and updated == current:
            break
        current = updated
    first = {name for name, record in records.items() if config.seat_first(record)}
    paused = {name: config.seat_paused(record) for name, record in records.items()
              if record is not None}
    return current, first, paused, records


def _seat_edge(seat, paused, records):
    mark = paused.get(seat)
    observed = _play_stamp(_slot_stamp)
    if mark is None:
        return None, None, None, observed
    record = records[seat]
    played = None if mark else _play_stamp(config.seat_played, record, observed=observed)
    edge = played.wall if played else _seat_paused_at(record)
    return mark, edge, played, observed


# Memory is what admission guards, and the CPU only once the runs building stand still for it
# longer than they run (`_starved_reason`): CPU is shared, and a check given less of it only runs
# slower, while the heavy-suite turns and the line's CPU weights pace the CPU-heavy work.
MEMORY_PRESSURE_LIMIT = 10   # runs stalled on memory a tenth of the time
MEMORY_KINDS = "memory", "unit memory"      # the host's gate and its groups', as a wait names them


def _total_mb(readings):
    total = host._reading(readings, "mem_total_mb", "total_mb", "mem_total")
    return total if run_record.finite_number(total) and total > 0 else 0


def _free_mb(readings):
    return host._reading(readings, "free_mb", "mem_available_mb", "mem_available")


def resource_limits(readings):
    """Resolve configured gates against one host-reading snapshot."""
    cpus = host._reading(readings, "cpus", "nproc") or 1
    return config.min_free_mb(_total_mb(readings)), config.max_load(cpus)


def _load(value):
    return "?" if value is None else f"{value:g}"


def _run_readings(**modes):
    if not modes.get("shared_memory"):
        modes["inherit_cpu"] = modes.get("check") or (lambda: not orch.user_manager())
        modes.setdefault("cpu_peers", _cpu_peers)
    return host.host_readings(slice_dir=orch.slice_cgroup, cpu_dir=orch.run_slice_cgroup,
                              **{mode: on for mode, on in modes.items()
                                 if on or mode == "task_peers" and on is not None})


def host_status_line():
    """The host-admission header at the top of human ``ak run status`` output.

    Two lines: the admission gates, then the heavy-suite turns in force and whether
    an explicit `max_gates` pins them or the slice's headroom derives them.  Only a
    pinned `max_load` reads the load, so only it shows it.
    A third names each seat holding a core (`cores.holding`), while one is: a seat's own shell
    takes from the room `derived_heavy_limit` reads, and only that seat is told.
    """
    since, readings = time.time(), _run_readings()
    minimum, maximum = resource_limits(readings)
    cpus = host._reading(readings, "cpus", "nproc") or 1
    gates, signal = [], ""
    if minimum:
        gates.append(f"≥ {host._g(minimum)} G free")
    if config.max_load_is_set():
        if maximum:
            gates.append(f"load ≤ {_load(maximum)}")
        signal = f" · load {_load(host._reading(readings, 'load', 'load1'))}"
    admitted = ("a run is admitted while " + " and ".join(gates) if gates else
                "a run is admitted (host memory and load gates off)")
    try:
        pinned = config.max_gates()
    except config.Error:
        pinned = None
    if pinned is not None:
        heavy = ("heavy suites: no cap (pinned)" if not pinned else
                 f"heavy suites: {pinned} at once (pinned)")
    else:
        heavy = f"heavy suites: {derived_heavy_limit(readings, since=since)} at once (derived)"
    segment = ""
    unit = host._unit_memory(readings)
    if unit and len(unit) > 3 and unit[3]:
        segment = f" · {unit[3]} {host._g(unit[0])} of {host._g(unit[1])} G in use{_in_swap(unit)}"
    ours, name = host._slice_or_unit_memory(readings), orch.slice_cgroup().name
    # From a shell outside it, ak's slice is not the unit above, yet its swap is what a wait names.
    if ours and ours[4] and ours != unit and not (unit and unit[3] == name):
        segment += f" · {name} {host._g(ours[0])} of {host._g(ours[1])} G in use{_in_swap(ours)}"
    named = "" if (who := machines.label(machines.HERE)) == machines.HERE else f"{who} · "
    first = (f"host: {named}{int(cpus)} cpus{signal} · "
             f"{host._g(_free_mb(readings))} G free{segment} · "
             f"{admitted}")
    held = " · ".join(f"{seat} {terminal.format_age(seconds)}"
                       for seat, seconds in cores.holding(watch.load_state()))
    return f"{first}\n{heavy}" + (
        f"\nseats holding {cores.FLOOR:g} of a core or more: {held}" if held else "")


def _verified_active(state):
    """Whether `state`'s recorded process is verified live; damaged fingerprints count as none,
    so one damaged record neither crashes admission nor probes an unverified PID."""
    try:
        return run_record.process_active(state)
    except run_record.UnreadableIdentity:
        return False


def slot_place(state):
    """`holding` for a top-level run holding its slot, `waiting` for one waiting for it, a dead
    waiter included, which the tick resumes; else None."""
    if state.get("run_depth", 0):
        return None
    if state.get("state") == "running" and _verified_active(state):
        return "holding"
    if state.get("state") == "queued" and state.get("slot_waiting"):
        return "waiting"
    return None


def slot_counts(state, *, remember=False, saved_turns=None):
    """Live slot owners, top-level receipts ahead of this one (including dead waiters), and
    the other waiters' run ids in queue order. Under slot_lock, `remember` saves the queue."""
    holders, ahead, queue, turns = _slot_census(state, saved_turns=saved_turns)
    if remember:
        _save_queue(len(holders), queue, turns=turns, poller=state.get("run_id"), confirm_head=False)
    return len(holders), ahead, _other_waiters(queue, state)


def _other_waiters(queue, state):
    own = state.get("run_id") or ""
    return [other for other in queue if other != own]


def _slot_places(state):
    for _, other in run_record.unended():
        if other.get("run_id") != state.get("run_id"):
            yield other, slot_place(other)


def _paused_out(state, sessions=None, paused=None):
    """Whether pause excludes this run. None leaves it in line but cannot confirm Play."""
    name = transitions.launched_name(state)
    if not name:
        return None
    if transitions.slot_started(state):
        return False
    if sessions is None or paused is None:
        sessions, _, paused, _ = _slot_sessions([state])
    return paused.get(sessions.get(name)) and bool(slot_order(state)[0])


def _slot_census(state, *, green=False, saved_turns=None):
    """Keep the owners for the host checks and the ranked batches for the grant."""
    holders, waiting = [], [state]
    for other, place in _slot_places(state):
        if place == "holding":
            holders.append(other)
        elif place == "waiting":
            waiting.append(other)
    own = transitions.launched_name(state)
    edge_for = own if own and not transitions.slot_started(state) else ""
    sessions, first, paused, records = _slot_sessions(waiting)
    seat = sessions.get(own)
    own_paused = paused_at = played = observed = None
    if edge_for:
        own_paused, paused_at, played, observed = _seat_edge(seat, paused, records)
    exempt = None
    if (capture := _active_capture()) is not None and capture.get("census") is state:
        capture["seat_first"] = seat in first
    # The owner, 17 Dec 2026, on what a pause leaves going: "let them finish their work, btu then
    # not continue".  A run yet to hold its first slot is in no line until play, ahead of nobody.
    waiting = [other for other in waiting if not _paused_out(other, sessions, paused)]
    # One held for its project's setup leaves the line to runs of other projects (`claim_slot`).
    waiting = [other for other in waiting if other.get("slot_wait_kind") != "setup"]
    # A pending run carries its batch's turns through a rename, within its priority only.
    if saved_turns is None:
        saved_turns = slot_queue()[5]
    previous = {(seat[:3], run_id): count for seat, (count, pending) in saved_turns.items()
                for run_id in pending if isinstance(run_id, str)}
    batches, counts, floor = {}, {}, {}
    for other in waiting:
        order = slot_order(other)
        priority, run_id = order[:3], order[-1]
        name = sessions.get(transitions.launched_name(other), "")
        if edge_for and other is state:
            # A paused claimant only got here by exemption. A held install can
            # lose its place between that check, this ranking and the host gates.
            exempt = own_paused is True or not order[0]
        # A seatless run has its own turn even if a seat shares its run id.
        seat = (*priority, name, "" if name else run_id)
        batches.setdefault(seat, []).append(order[3:])
        if (count := previous.get((priority, run_id))) is not None:
            counts[seat] = max(count, counts.get(seat, 0))
            floor[priority] = max(count, floor.get(priority, 0))
    # A new batch joins the back of its priority's round, level with the seat served most. From
    # 0, or level with the least, it went ahead of every seat still working down an older batch:
    # one whose backlog outlived the other seats' batches got no slot for four days while they
    # took about 300.
    turns, orders = {}, []
    for seat, batch in batches.items():
        count = counts.get(seat, floor.get(seat[:3], 0))
        turns[seat] = (count, [run_id for _, run_id in batch])
        # Owner, 21 Dec 2026: "instead of having an order for priority, instead we just have
        # two classes. One with high priorty, and just the others." "always the first session
        # gets all hardware requirements it needs, if some is left then the second gets some".
        # Only sort by the mark so changing it preserves the round a new batch joined.
        group = (seat[3] not in first, *seat[:3])
        for rank, arrival in enumerate(sorted(batch), count):
            orders.append((*group, rank, *arrival))
    orders.sort()
    queue = [order[-1] for order in orders]
    own = state.get("run_id") or ""
    ahead = queue.index(own) if own in queue else None
    _REFUSAL.seat = paused_at, own_paused, exempt, played, observed
    # Green deliveries can pass every waiter in their own class.
    if green and orders[ahead][0] == orders[0][0]:
        ahead = 0
    return holders, ahead, queue, turns


def seat_full(seat, launches):
    """Why that seat may not launch that many more runs, or None: a seat may have as many runs
    waiting for a slot as holding one (`slot_place`), and always one, and each launch waits until
    it holds one.  Seats launched everything at once, so the queue outgrew what the host could
    check and a seat's urgent work sat behind its own; a host admitting more runs lets more wait.
    The reason names the run to `ak wait` for: the one that has held its slot longest, else the
    oldest waiting. A busy seat raises RecordBusy so the launch can release the host lock."""
    holding, waiting = [], []
    runs = run_record.unended()
    with config.locked_session_name(seat, wait=False) as seat:
        mine = transitions.runs_by_seat(runs).get(seat, [])
    for directory, other in mine:
        place = slot_place(other)
        if place == "holding":
            holding.append((transitions.slot_started(other), directory.name))
        elif place == "waiting":
            waiting.append((transitions.first_queued(other), directory.name))
    room = max(len(holding), 1) - len(waiting)
    if launches <= room:
        return None
    first = min(holding or waiting, default=None)
    return (f"{seat} may have as many runs waiting for a slot as holding one, and always one: "
            f"it has {len(waiting)} waiting and {len(holding)} holding, so room for "
            f"{max(room, 0)} more, not {launches}; "
            + (f"`ak wait {first[1]}`, then launch again" if first else "launch one at a time"))


_HEAD_MARKERS = ("a", "b")


def _head_confirmed(state, marker):
    if "slot_wait_turn" in state:
        since = state.get("slot_wait_since")
        if not (run_record.finite_number(since) and since > 0
                and state["slot_wait_turn"] == [transitions.first_queued(state), since]):
            return False
    return marker is False or (marker in _HEAD_MARKERS and state.get("slot_wait_head") == marker)


def _save_queue(running, queue, let_in=None, turns=None, *, poller=None, refusal=None, confirm_head=True):
    """Under slot_lock: the queue as this poll decided it, for the waiters behind its first,
    since when that first has waited there while polled (`first_in_line`), how long the last
    20 firsts waited there before they were let in (`let_in`, the state this poll lets in), kept
    across gaps in the polling, and when the last run went in."""
    path, now = config.RUNS / ".slots.queue", time.time()
    waits = first_in_line(now)
    previous = _read_queue()
    saved, head_since, unconfirmed, _ = previous
    took = saved[4]
    turns = saved[5] if turns is None else turns
    # A stall's wait is no pace: counted, each one let in would raise the next one's bar.
    if waits and let_in and let_in.get("run_id") == waits[0] and not let_in.get("slot_stall"):
        took = [*took, now - waits[1]][-20:]
    since = waits[1] if waits and queue[:1] == [waits[0]] else now
    remaining = set(queue)
    batches = []
    for seat, (count, pending) in turns.items():
        # Charge the batch we ranked even if the seat changed names before the grant.
        if let_in and let_in.get("run_id") in pending:
            count += 1
        pending = [run_id for run_id in pending if run_id in remaining]
        if pending:
            batches.append([*seat, count, pending])
    snapshot = {"at": now, "running": running, "queue": queue, "since": since,
                "took": took, "last_in": now if let_in else saved[6], "turns": batches}
    author = let_in.get("run_id") if let_in else poller
    if queue and author:
        snapshot["poller"] = author
    # A peer can restore first place, but only the head can confirm its refusal.
    same_head = queue[:1] == saved[2][:1]
    marker = False
    if queue and (not confirm_head or queue[0] != poller):
        marker = unconfirmed if same_head else True
    elif queue and refusal is not None:
        if not same_head or not _head_confirmed(refusal, unconfirmed):
            # The queue write can outlive this poll. The receipt may have no date
            # or the very same date, so choose a marker it cannot already confirm.
            a, b = _HEAD_MARKERS
            marker = b if refusal.get("slot_wait_head") == a else a
        elif "slot_wait_turn" in refusal:
            # A peer may have lost the earlier head date when the clock stepped back.
            head_since = min(head_since, refusal["slot_wait_since"])
    if marker is not False:
        snapshot["head_unconfirmed"] = marker if marker in _HEAD_MARKERS else True
    # A gap restarts the stall clock even if a peer polls first. Keep the earlier
    # start for refusal receipts only while the same run still heads the queue.
    if queue and same_head and 0 < head_since < since:
        snapshot["head_since"] = head_since
    temp = path.with_name(".slots.queue.tmp")
    temp.write_text(json.dumps(snapshot))
    temp.replace(path)
    return now, since, previous, marker


def slot_queue():
    """(when, live slot owners, waiting run ids first in line first, since when that first has
    waited there, the waits there of the last firsts let in, admitted turns and remaining
    waiters by seat, when the last run went in) as the last poll left them."""
    return _queue_snapshot()[0]


def _queue_snapshot(*, strict=False):
    """Queue, uninterrupted start at the front and the head's confirmation marker."""
    return _read_queue(strict=strict)[:3]


def _read_queue(*, strict=False):
    try:
        saved = json.loads(config.read_regular(config.RUNS / ".slots.queue").decode())
        line = (float(saved["at"]), int(saved["running"]),
                [str(run_id) for run_id in saved["queue"]], float(saved.get("since") or 0),
                [float(wait) for wait in saved.get("took") or []],
                {tuple(turn[:-2]): (int(turn[-2]), tuple(turn[-1]))
                 for turn in saved.get("turns", []) if len(turn) == 7},
                float(saved.get("last_in") or 0))
        head = saved.get("head_since")
        since = head if run_record.finite_number(head) and 0 < head < line[3] else line[3]
        return line, since, saved.get("head_unconfirmed", False), saved.get("poller")
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        # A legacy receipt can predate the file. A failed read cannot confirm it.
        if strict and not isinstance(exc, FileNotFoundError):
            raise
        return (0.0, 0, [], 0.0, [], {}, 0.0), 0.0, None, None


def first_in_line(now):
    """(the run first in line for a slot, since when it has waited there, how many wait behind
    it, the waits there of the last firsts let in) while a poll rewrote the queue within three
    of the last in line counting it again (`waiter.stale_after`), for `stuck`; after a gap, a new
    wait.  A poll newer than `now`, one that ran while the caller read, is the same wait."""
    at, _, queue, since, took, *_ = slot_queue()
    if queue and since and now - at < waiter.stale_after(len(queue) - 1, SLOT_POLL) + 3 * SLOT_POLL:
        return queue[0], since, len(queue) - 1, took
    return None


def behind_first(run_id):
    """How many runs the queue still has ahead of this run (`waiter.places_ahead`).

    Such a run skips its poll: it reads no record and takes no lock.
    """
    return waiter.places_ahead(config.RUNS / ".slots.queue", run_id, time.time, SLOT_POLL)


def _holders(state):
    """The records of the other runs holding a slot (`slot_place`)."""
    return (other for other, place in _slot_places(state) if place == "holding")


def frozen_runs(state, holders=None):
    """Admitted runs the host has frozen: slot owners whose process is held.

    A frozen run adds no load, so the load gate keeps refilling behind it and the
    thaw lands every run at once. The same owners slot_counts counts, asked of the
    process itself, so a dead run and a reused pid count nothing.
    """
    if holders is None:
        holders = _holders(state)
    return sum(1 for other in holders if host.frozen_cgroup(other.get("pid")))


def _shows_nothing_yet(run):
    """inf while `run` launched no worker since it went in, when it last did while that is under
    `STARTING` ago, else False.  Peaks settled within 110 s on 2 Nov 2026; then the readings show
    what it holds.  A turn on another machine holds 43 MiB here: counted to a median of 763 for
    life, 9 such held 22 runs in line."""
    try:
        st = (config.RUNS / str(run.get("run_id")) / worker.LAUNCHED).stat()
    except FileNotFoundError:
        return _NO_LAUNCH
    except OSError:
        return _UNKNOWN_LAUNCH
    if st.st_mtime < (run.get("slot_started_at") or 0):
        return _NO_LAUNCH
    return time.time() - st.st_mtime < STARTING and _LaunchTime(st.st_mtime, st.st_mtime_ns, st.st_ino)


def _run_peak(run, default, forecasts=None):
    """Exact checkout forecast for `run`, else `default`."""
    repo = run.get("repo") if forecasts else None
    return forecasts.get(repo, default) if type(repo) is str else default


def _starting(state, peak, holders=None, forecasts=None, growing=None, observed=None):
    """(MB, runs): what the runs holding a slot that show nothing yet may still grow by, each
    run's projected peak less its own peak so far, never below 0, and how many may still.
    `growing`, when given, gains the (MB, `_shows_nothing_yet`) of each that may.
    `observed`, when given, gains `(holder_index, StartingHolder)` for every starting holder."""
    if holders is None:
        holders = _holders(state)
    # A retry after the stat can reuse both the inode and the timestamp.
    cutoff_ns = time.monotonic_ns() if observed is not None else None
    starters = [(index, other, at) for index, other in enumerate(holders)
                if (at := _shows_nothing_yet(other))]
    run_ids = [other.get("run_id") for _, other, _ in starters]
    launch_peaks = (launch_memory.peak_query(
        [(index, other, at.ns) for index, other, at in starters], cutoff_ns)
        if observed is not None else None)
    so_far = (history.peaks_so_far(run_ids, launch_peaks)
              if launch_peaks is not None else history.peaks_so_far(run_ids))
    growth = []
    for index, other, at in starters:
        measured = so_far.get(other.get("run_id"))
        mb = _run_peak(other, peak, forecasts) - (measured or 0)
        if mb > 0:
            growth.append((mb, at))
        if observed is not None and (copied := _copy_for_observe(other)) is not _FAILED:
            observed.append((index, StartingHolder(
                copied, at.ns, measured, max(0, mb), at.inode, cutoff_ns,
                launch_peaks.get(index) if launch_peaks is not None else None)))
        else:
            observed = None
    if growing is not None:
        growing.extend(growth)
    return sum(mb for mb, _ in growth), len(growth)


def _still(starting):
    """`, N starting runs may take M G more` while some may, else ""."""
    mb, runs = starting
    return (f", {runs} starting run{'s' if runs != 1 else ''} may take {host._g(mb)} G more"
            if runs else "")


_SLOT_POSITION = "waiting for a slot · "


def slot_line(ahead):
    """The queue wait's sentence: "ahead" is only the runs queued before this one.
    A paused seat's is in none."""
    if ahead is None:
        return "waiting · its session is paused"
    return f"{_SLOT_POSITION}{ahead} ahead"


def _slot_seat(state, name):
    """A failed seat lookup leaves the saved queue position intact."""
    try:
        sessions, _, paused, records = _slot_sessions([state])
        return _seat_edge(sessions.get(name), paused, records)
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return None, None, None, None


_SlotDisplay = namedtuple("_SlotDisplay", "ahead exempt paused edge resumed saved previous",
                          defaults=(False, None, None, False, False, None))


def _earlier_play(state, queued):
    # A launcher can hand this entry to another process, and a confirmed
    # poll clears the head marker. Neither changes which Play it observed.
    play = state.get("slot_wait_play")
    if (isinstance(play, dict) and type(play.get("priority")) is bool and play.get("queued") == queued
            and isinstance(play.get("owner"), list) and play["owner"][:2] == _play_owner(state)[:2]
            and _valid_refusal_interval(play.get("since"), play.get("at"), play.get("at"))):
        return play
    return {}


def _slot_display(state, started, queue, turns):
    """Project this refusal from one queue and seat reading, without ranking peers."""
    run_id = run_record.text(state, "run_id")
    try:
        ahead = queue.index(run_id)
    except ValueError:
        ahead = None
    name = transitions.launched_name(state)
    if not name:
        return _SlotDisplay(ahead)

    queued = transitions.first_queued(state)
    since, last = state.get("slot_wait_since"), state.get("slot_wait_at")
    dated = _valid_refusal_interval(since, last, last)
    saved = _previous_play(state, queued, _play_owner(state)) if dated else {}
    previous = _earlier_play(state, queued) if ahead == 0 and dated and not saved else {}
    wait = state.get("waiting_on")
    exempt = started or _explicit_priority(state, wait if isinstance(wait, dict) else {}) or saved.get("priority")
    # A peer's batch can tell us who bypasses Pause now, not who bypassed a Play
    # during a dated wait. Only this worker's receipt can establish that.
    priority = not saved and ahead is not None and any(
        key[0] is False and all(type(bit) is bool for bit in key[:3]) and run_id in pending
        for key, (_, pending) in turns.items())
    if exempt or (priority and (not dated or state.get("slot_wait_kind") == "paused")):
        return _SlotDisplay(ahead, exempt=True, paused=False, saved=bool(saved), previous=previous)

    mark, edge, played, observed = _slot_seat(state, name)
    resumed = False
    if mark is False:
        if dated:
            evidence = previous or saved
            through, last_edge, priority_at = _play_evidence(evidence, observed)
            resumed = _new_play(played, through, edge, last_edge, evidence.get("since", since), priority_at)
        elif not any(key in state for key in SLOT_WAIT_CLOCK):
            resumed = run_record.finite_number(edge) and edge > queued
    return _SlotDisplay(ahead, priority, False if priority else mark, edge, resumed, bool(saved), previous)


def _display_head(state, view, at, head_since, marker, now):
    """Whether the head's refusal still applies, and the start it can prove."""
    since, last = state.get("slot_wait_since"), state.get("slot_wait_at")
    confirmed = _head_confirmed(state, marker)
    previous = view.previous or {}
    if (view.saved or not _valid_refusal_interval(since, last, last)
            or (confirmed and not (previous or view.edge))
            or (previous.get("at") == last and previous.get("since") == since)):
        return confirmed and not view.resumed, since

    # An older worker can advance the sample while leaving the preceding
    # worker's Play and turn in place. A peer can advance the snapshot but
    # the wall clock catching up alone cannot confirm a later sample.
    if not (run_record.finite_number(at) and 0 < head_since <= last <= at and last <= now
            and transitions.first_queued(state) <= since):
        return False, None
    if previous and (previous["at"] >= last or (since != previous["since"] and since <= previous["at"])):
        return False, None
    if not confirmed:
        turn = state.get("slot_wait_turn")
        if not (isinstance(turn, list) and len(turn) == 2):
            return False, None
        start = previous.get("since", turn[1])
        if not _head_confirmed(dict(state, slot_wait_since=start), marker) or start >= since:
            return False, None
        # With only the old turn, a different start is certain on its first sample.
        if not previous and since != last:
            since = None
    if view.resumed and not previous.get("at", 0) < view.edge < last:
        return False, None
    if since is not None and (head_since > since or (view.resumed and since <= view.edge)):
        since = None
    return True, since


def slot_note(state):
    # A peer's poll can drop a paused waiter or put a resumed one first before the
    # waiter's own poll updates its reason. Setup takes precedence as in claim_slot.
    kind = state.get("slot_wait_kind")
    reason = (run_record.text(state, "slot_wait_reason") or "").strip()
    saved_pause = kind == "paused" or reason == slot_line(None)
    if kind == "setup":
        return reason if reason and not saved_pause else "waiting for setup"
    try:
        with update._raise_on_git_timeout():
            try:
                (at, _, queue, _, _, turns, _), head_since, unconfirmed = _queue_snapshot(strict=True)
            except (run_record.StopRequested, gitcall.Stopped):
                raise
            except Exception:
                at, queue, turns, unconfirmed = None, [], {}, None
            view = _slot_display(state, transitions.slot_started(state), queue, turns)
            ahead = view.ahead
            if view.paused:
                return slot_line(None)
            if ahead is not None:
                if (ahead or not reason or saved_pause or reason.startswith(_SLOT_POSITION)
                        or not _display_head(state, view, at, head_since, unconfirmed, time.time())[0]):
                    return slot_line(ahead)
                return reason
            if saved_pause:
                reason = slot_line(None) if view.paused is None else ""
            elif view.saved or view.resumed:
                return "waiting for a slot"
            elif (reason and state.get("slot_waiting") is not False
                  and not reason.startswith(_SLOT_POSITION)):
                if at is None:
                    return "waiting for a slot"
                can_pause = bool(transitions.launched_name(state)) and not view.exempt
                if at and at >= transitions.first_queued(state) and (queue or can_pause):
                    reason = ""
                elif can_pause and view.edge is None:
                    # Without a readable seat and pause edge, a missing or older queue cannot confirm the refusal.
                    return "waiting for a slot"
            if reason:
                return reason
            if at is None or view.exempt:
                return "waiting for a slot"
            return slot_line(slot_counts(state, saved_turns=turns)[1])
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        # Reading ~/agentkit or scanning runs failed; omit the count rather than disturb display.
        return "waiting for a slot"


def _in_swap(memory):
    """` · N G in swap` for a (used, high, raw, name, swap) reading holding swap, else ""."""
    return f" · {host._g(memory[4])} G in swap" if memory and memory[4] else ""


def _free_reason(readings, minimum, starting=(0, 0), peak=None):
    """Hold while available memory after starting growth falls below `minimum` or a measured `peak`.
    `_strain` omits `peak` and `starting` so stall escapes check actual physical strain alone."""
    free = _free_mb(readings)
    if not (minimum and minimum > 0) or free is None:
        return None, None
    remaining = free - starting[0]
    if remaining < minimum:
        return (f"waiting for memory · {host._g(free)} G free{_still(starting)}, "
                f"needs {host._g(minimum)} G", "memory")
    if peak is not None and remaining < peak:
        return (f"waiting for memory · {host._g(free)} G free{_still(starting)}, "
                f"a run needs {host._g(peak)} G", "memory")
    return None, None


def _memory_pressure_reason(readings):
    pressure = host._reading(readings, "slice_memory_pressure")
    if pressure is not None and pressure > MEMORY_PRESSURE_LIMIT:
        return (f"waiting for ak's memory · pressure {pressure:g}%, limit {MEMORY_PRESSURE_LIMIT}%"
                f"{_in_swap(host._slice_or_unit_memory(readings))}", "unit memory")
    return None, None


def _starved_reason(readings):
    """(reason, kind) while the runs building stand still for want of a CPU longer than they run
    on one (`host._building`), else (None, None): a run let in then adds only waiting (12 Nov
    2026: 54 building waited 16 to 28 cores' worth for the 5 to 7 they ran on, and a line's check
    crawled beside them).  Host load and pressure as a percent each need a limit no one number
    fits (#74, #1775); this sets none.  Unread, or with nothing building, it admits."""
    used = host._reading(readings, "building_cpu_used")
    waited = host._reading(readings, "building_cpu_waited")
    if used is not None and waited is not None and waited > used:
        waiting, running = f"{round(waited, 1):g}", f"{round(used, 1):g}"
        if waiting == running or (used and running == "0"):
            detail = "runs spent more time waiting than running"
        else:
            detail = f"{waiting} cores waiting, {running} running"
        return f"waiting for the runs' CPU · {detail}", "cpu"
    return None, None


def _strain(readings, minimum):
    """(reason, kind) while the host really strains, else (None, None): its available memory or
    the kernel's own stall readings, all that holds a run stalled first in line."""
    for reason, kind in (_free_reason(readings, minimum), _memory_pressure_reason(readings)):
        if reason:
            return reason, kind
    return None, None


def _group_level(row):
    if (isinstance(row, (tuple, list)) and len(row) > 2
            and host._usable_mb(row[2]) and host._number(row[1]) is not None):
        return host._unit_memory({"unit_limits": [[row[2] - row[1], *row[2:]]]})


def _wait_reason(readings, minimum, maximum, peak=None, frozen=0, starting=(0, 0)):
    # An unreadable gate fails open, as the memory check before it did: a host
    # that cannot answer (no /proc on macOS, no cgroup file in a container)
    # must not queue every run forever.  `starting` is what runs let in may still take
    # (`_starting`), counted against both memory gates.
    reason, kind = _free_reason(readings, minimum, starting, peak)
    if reason:
        return reason, kind
    load = host._reading(readings, "load", "load1", "load_1m")
    if maximum and load is not None and load + frozen > maximum:
        if frozen:
            noun = "run" if frozen == 1 else "runs"
            return (f"waiting for the host to calm · load {_load(load)} + {frozen} "
                    f"frozen {noun}, limit {_load(maximum)}", "load")
        return f"waiting for the host to calm · load {_load(load)}, limit {_load(maximum)}", "load"
    reason, kind = _memory_pressure_reason(readings)
    if reason:
        return reason, kind
    unit = host._slice_or_unit_memory(readings)
    # The runs' swap past the slice's allowance takes room, as runs paging their test pieces
    # ran away (24 Oct 2026); seats' swap is bounded by their own caps and never holds a run.
    runs_swap = host._reading(readings, "runs_memory_swap_mb") or 0.0
    used = unit[0] + max(0.0, runs_swap - host.swap_allowance_mb(unit[1])) if unit else None
    # Each other group a new run shares bounds its RAM by itself (`memory_groups`).
    groups = g if isinstance(g := readings.get("memory_groups"), (tuple, list)) else ()
    levels = [(used, unit)] if unit else []
    levels += [(level[0], level) for row in groups if (level := _group_level(row))]
    for used, level in levels:
        room = level[1] - used
        if peak is not None and room - starting[0] < peak:
            return (f"waiting for the unit's memory · {host._g(room)} G left{_still(starting)}, "
                    f"a run needs {host._g(peak)} G{_in_swap(level)}", "unit memory")
        if peak is None and used > level[1] * .75:
            cache = "" if level[2] is None else f" in use ({host._g(level[2])} with cache)"
            return (f"waiting for the unit's memory · {host._g(used)} of {host._g(level[1])} G"
                    f"{cache}{_in_swap(level)}", "unit memory")
    return None, None


def _overlap_reason(readings, minimum, peak, starting):
    """Overlapping starts must also leave the physical reserve after the next run's peak,
    or a burst admitted against stale readings spends the reserve before any run grows."""
    free = _free_mb(readings)
    if starting[0] > 0 and minimum and minimum > 0 and free is not None:
        needed = starting[0] + peak + minimum
        # Fractional reserves (20% of RAM) and summed peaks round in binary float at equality.
        if free < needed and not math.isclose(free, needed, rel_tol=1e-12):
            return (f"waiting for memory · {host._g(free)} G free{_still(starting)}, "
                    f"a run needs {host._g(peak)} G above {host._g(minimum)} G reserve", "memory")
    return None, None


def _memory_fits(readings, minimum, peak, starting):
    return not (_wait_reason(readings, minimum, 0, peak, starting=starting)[0]
                or _overlap_reason(readings, minimum, peak, starting)[0])


def _relief(readings, minimum, peak, growing):
    """The earliest launch to age past `STARTING` within a poll that, with those before it, takes
    enough of `growing` (`_starting`) along for these readings to pass every memory gate, or None.
    Only a hint of when to look again: that look reads and judges everything anew."""
    now = time.time()
    for launch in sorted({at for _, at in growing if STARTING - (now - at) < SLOT_POLL}):
        left = [mb for mb, at in growing if at > launch]
        if _memory_fits(readings, minimum, peak, (sum(left), len(left))):
            return launch
    return None


def _task_room_reason(readings, holders, is_starting=None):
    """(reason, kind) while the runs slice or an ancestor lacks the threads a new run takes beside
    its live siblings (`host._task_room`, each unit once), else (None, None): past a task ceiling
    the kernel refuses a fork with CPU and RAM to spare.  A run grows from what its controller holds
    to the lower median of the settled siblings larger than that, else of those starting, which
    may grow as far; at an exhausted ceiling even a small one or the first alone fails."""
    room = readings.get("task_room")
    if not (isinstance(room, (tuple, list)) and len(room) == 3 and type(room[0]) is int
            and type(room[1]) is int and isinstance(room[2], (tuple, list))):
        return None, None
    headroom, own, rows = room
    units = [(row[0], [holders[i] for i in row[1]]) for row in rows
             if isinstance(row, (tuple, list)) and len(row) == 2 and type(row[0]) is int
             and isinstance(row[1], (tuple, list)) and row[1]
             and all(type(i) is int and 0 <= i < len(holders) for i in row[1])]
    if headroom <= 0 and (units or own > 0 and not rows):
        return "waiting for thread slots · 0 left", "count"
    if not units:
        return None, None
    largest = max(tasks for tasks, _ in units)
    # Room for even the largest, and every sibling growing to it, reads no holder's age.
    if largest <= own or headroom >= largest - own + sum(largest - tasks for tasks, _ in units):
        return None, None
    settled, starting = [], []
    check = _shows_nothing_yet if is_starting is None else is_starting
    for tasks, runs in units:
        (starting if any(map(check, runs)) else settled).append(tasks)
    sample = sorted(t for t in settled if t > own) or sorted(t for t in starting if t > own)
    if not sample:
        return None, None
    typical = sample[(len(sample) - 1) // 2]
    growth = [typical - tasks for tasks in starting if tasks < typical]
    if headroom >= typical - own + sum(growth):
        return None, None
    more = (f", {len(growth)} starting run{'s' if len(growth) != 1 else ''} may take "
            f"{sum(growth)} more" if growth else "")
    return f"waiting for thread slots · {headroom} left{more}, a run needs {typical - own}", "count"


def _run_units(run):
    return turns._scope_units(s) if turns.scope_is_real(s := run.get("scope")) else ()


def _host_admits(state, readings, is_first, holders):
    """The host gates (`_gates_admit`): False, the wait written on `state`, while one holds.

    A run stalled first in line (`stuck.slot_stall`) goes past every gate but the host's strain
    (`_strain`), `slot_stall` naming the one it went past: the gates derived from those readings
    were retuned again and again, and one held every run for 22 hours of a calm host.  Nothing
    goes past a disk about to fill (`gc.disk_short`)."""
    from . import gc    # here, not at the top: it reaches run
    if short := gc.disk_short():
        free, needs = map(host._g, short)
        return _held(state, f"waiting for disk · {free} G free, needs {needs} G", "disk")
    if readings is None:    # a run in its own scope starts work beside it; an unplaced one, here
        readings = _run_readings(shared_memory=True, units=_run_units(state), task_peers=[
            (i, other.get("pid"), u) for i, other in enumerate(holders) if (u := _run_units(other))])
    # Judged when this poll saved the queue, under the same lock (`claim_slot`): a pause since
    # is no gap in its polling, and judged later it read as one.
    if stuck.slot_stall(slot_queue()[0]) != state.get("run_id"):
        return _gates_admit(state, readings, is_first, holders)
    _OBSERVE.capture = None    # stall overrides are not ordinary gate decisions
    reason, kind = _strain(readings, resource_limits(readings)[0])
    if reason:
        return _held(state, reason, kind)
    if not _gates_admit(state, readings, is_first, holders):
        state["slot_stall"] = f"went in on a stall, past: {state['slot_wait_reason']}"
    return True


def _held(state, reason, kind):
    _REFUSAL.kind = kind
    state["slot_waited"] = True
    state["slot_wait_reason"], state["slot_wait_kind"] = reason, kind
    return False


def _gates_admit(state, readings, is_first, holders):
    """The host gates, with what runs let in may still take counted against memory: readings
    lag what a run just let in will use (30 Oct 2026: 43 at once hit the process limit).  With
    nothing measured to count, a run waits a poll after the last let in instead."""
    minimum, maximum = resource_limits(readings)
    if is_first:
        maximum = 0
    forecasts = history.PeakPrices()
    global_peak = history.recent_peak_rss_mb(forecasts)
    peak = None if global_peak is None else _run_peak(state, global_peak, forecasts)
    capture = _active_capture()
    observed = [] if capture is not None and peak is not None else None
    growing = []
    starting = (0, 0) if global_peak is None else _starting(
        state, global_peak, holders, forecasts, growing, observed)
    pinned = config.max_load_is_set()
    load_max, frozen = (maximum, 0) if pinned else (0, 0)
    if pinned:
        load = host._reading(readings, "load", "load1", "load_1m")
        if maximum and load is not None and load <= maximum:
            # A frozen run adds no load, so the gate reads low behind it; each one
            # counts 1 against the limit. Counted only while the load alone passes:
            # past the limit the wait says so already, and no cgroup is read.
            frozen = frozen_runs(state, holders)
        reason, kind = _wait_reason(readings, minimum, maximum, peak, frozen, starting)
        # The kernel's load average tells nothing of a frozen run or an injected load.
        if kind == "load" and not frozen and host._injected() is None:
            _REFUSAL.probe = functools.partial(_load_state, maximum)
    else:
        reason, kind = _wait_reason(readings, minimum, 0, peak, starting=starting)
    cpu_exempt = None
    if not (reason or is_first):
        reason, kind = _starved_reason(readings)
        if reason:
            cpu_exempt = bool(transitions.launched_first(state))
            if cpu_exempt:
                reason = None    # it outweighs the runs that stand still (`run.weigh`)
        if reason:
            _REFUSAL.bound = host._reading(readings, "cpus", "nproc")
    if not reason:
        reason, kind = _overlap_reason(readings, minimum, peak, starting)
    task_blocked = None
    if reason:
        if kind in MEMORY_KINDS:
            _REFUSAL.bound = _relief(readings, minimum, peak, growing)
            if _REFUSAL.bound is None and host._injected() is None:
                if kind == "memory":
                    _REFUSAL.probe = functools.partial(_memory_state, minimum, peak, starting)
                elif limits := _measured_limits(readings):
                    _REFUSAL.probe = functools.partial(
                        _group_state, _run_units(state), limits, minimum, peak, starting)
        admitted = _held(state, reason, kind)
    elif (task_reason := _task_room_reason(readings, holders))[0]:
        task_blocked, admitted = True, _held(state, *task_reason)
    elif peak is None and 0 <= time.time() - slot_queue()[6] < SLOT_POLL:
        # Named with the readings behind it, rather than the count sentence nothing waits on.
        # The kind stays whatever gate (if any) actually delayed this wait.
        free = host._g(_free_mb(readings))
        state["slot_wait_reason"] = f"waiting for steady readings · {free} G free"
        if pinned:
            load = host._reading(readings, "load", "load1", "load_1m")
            state["slot_wait_reason"] += f", load {_load(load)}"
        return False
    else:
        task_blocked, admitted = False, True
    if observed is not None and _active_capture() is capture and (copied := _copy_for_observe(readings)) is not _FAILED:
        if task_blocked is None:
            flags = tuple(i in {idx for idx, _ in observed} for i in range(len(holders)))
            task_blocked = bool(_task_room_reason(copied, flags, is_starting=bool)[0])
        exempt = bool(is_first or (capture.get("seat_first") if cpu_exempt is None else cpu_exempt))
        capture["decision"] = AdmissionDecision(
            forecasts, global_peak, capture["state"], capture["state"].get("run_id") or "",
            capture["queue_since"], capture["at"], admitted, peak, starting, _free_mb(readings),
            minimum, tuple(h for _, h in observed),
            _replayer(copied, minimum, load_max, frozen, exempt, task_blocked))
    return admitted


def claim_slot(state, readings=None, launch=False):
    """Called under slot_lock: queue order, seat turns and the host gates decide admission.  A
    gated `launch` only records why it waits: its waiter owns the start."""
    frame, previous = getattr(_OBSERVE, "frame", None), getattr(_OBSERVE, "capture", None)
    capture = {} if frame is not None and previous is None and not launch else None
    _OBSERVE.capture = capture if capture is not None else (_REENTRANT if previous is not None else None)
    try:
        admitted = _claim_slot(state, readings, launch)
    finally:
        _OBSERVE.capture = previous
    if capture is not None and "decision" in capture:
        decision = capture["decision"]
        if admitted:
            # Only the state _let_in just wrote identifies this slot. A retry may have an old one.
            decision = decision._replace(slot_started_at=state["slot_started_at"],
                                         slot_boot=run_record.process_boot(state))
        frame.append(decision)
    return admitted


SLOT_WAIT_CLOCK = ("slot_wait_since", "slot_wait_at", "slot_wait_head", "slot_wait_turn", "slot_wait_play")


def _wait_cause(state):
    reason = run_record.text(state, "slot_wait_reason")
    if not reason:
        return None
    head, sep, detail = reason.partition(" · ")
    head = head.strip()
    if not head or (sep and not detail.strip()):
        return None
    if head == "waiting for steady readings":
        kind = state.get("slot_wait_kind")
        if kind is not None and (not isinstance(kind, str) or kind in ("", "paused", "setup")):
            return None
        return ("steady", head)
    kind = run_record.text(state, "slot_wait_kind")
    return (kind, head) if kind else None


def _same_place(previous, state, ahead, since):
    (_, _, queue, *_), head_since, unconfirmed, _ = previous
    run_id = state.get("run_id") or ""
    if run_id not in queue:
        return ahead is None
    if queue[0] != run_id:
        return bool(ahead)
    return (ahead == 0 and _head_confirmed(state, unconfirmed)
            and ("slot_wait_turn" in state or 0 < head_since <= since))


def _valid_refusal_interval(since, last, now):
    """After a clock correction only the last sample may be in the future."""
    return (run_record.finite_number(since) and run_record.finite_number(last)
            and run_record.finite_number(now) and 0 < since <= last and since <= now)


def _play_owner(state):
    return [state.get("run_id"), transitions.launched_name(state), state.get("pid"), state.get("process_identity")]


def _previous_play(state, queued, owner):
    # A previous launch or an older worker may have left these fields in place
    # while dating a different refusal. A peer's queue poll can't confirm them.
    play = state.get("slot_wait_play")
    if (isinstance(play, dict) and type(play.get("priority")) is bool
            and play.get("since") == state.get("slot_wait_since")
            and play.get("at") == state.get("slot_wait_at") and play.get("queued") == queued
            and play.get("head") == state.get("slot_wait_head") and play.get("owner") == owner):
        return play
    return {}


def _play_evidence(saved, observed):
    through = _play_stamp(pair_clock.read, saved["through"], observed=observed) if saved.get("through") else None
    last_edge = saved.get("edge")
    if not run_record.finite_number(last_edge) or last_edge < 0:
        last_edge = None
    return through, last_edge, transitions._first_time(saved.get("priority_at")) or None


def _legacy_priority_at(previous, run_id, since, last):
    # A clock step can put a peer's later poll inside this refusal. Without
    # a poller name the queue still shows priority at its own sample time.
    (at, _, queue, _, _, turns, _), _, _, poller = previous
    if poller not in (None, run_id) or not since < at <= last:
        return None
    if run_id in queue and any(
            key[0] is False and all(type(bit) is bool for bit in key[:3]) and run_id in pending
            for key, (_, pending) in turns.items()):
        return at


def _new_play(played, through, edge, last_edge, since, priority_at):
    if played and through and played.boot == through.boot:
        return played.since > through.since
    if not edge:
        return False
    if last_edge is not None:
        return edge != last_edge
    return edge > max(since, priority_at or 0)


def _record_refusal(state, prior, ahead, now=None, *, marker=False):
    """Date this refusal and the start of its uninterrupted cause."""
    now = time.time() if now is None else now
    prev_cause, prev_queued, previous, (paused_at, paused, priority, played, observed) = prior
    prev_since, prev_at = state.get("slot_wait_since"), state.get("slot_wait_at")
    cause = _wait_cause(state)
    owner = _play_owner(state)
    waiting = (state.get("state") in (None, "queued") and state.get("slot_waiting") is not False
               and _valid_refusal_interval(prev_since, prev_at, prev_at))
    saved = _previous_play(state, prev_queued, owner) if waiting and priority is not None else {}
    through, last_edge, priority_at = _play_evidence(saved, observed)
    resumed = (waiting and priority is not None and prev_cause and prev_cause[0] == "paused"
               and prev_at == prev_queued)
    if waiting and priority is False and (saved or not resumed):
        if not saved:
            priority_at = _legacy_priority_at(previous, state.get("run_id"), prev_since, prev_at)
        if paused is False:
            resumed = _new_play(played, through, paused_at, last_edge, prev_since, priority_at)
    keep = (
        waiting and cause is not None and cause == prev_cause and not resumed
        and run_record.finite_number(now) and prev_since <= now
        and _same_place(previous, state, ahead, prev_since)
        and not prev_since < transitions.slot_started(state) <= now
    )
    if keep and cause[0] == "paused":
        keep = (prev_queued == prev_at <= now
                and run_record.finite_number(paused_at) and 0 < paused_at <= prev_since
                and transitions._first_time(state.get("started_at")) <= prev_since)
    elif keep and (ahead != 0 or "slot_wait_turn" not in state):
        # A count after Pause or Play already belongs to this queue entry, even
        # if the wall clock has only just caught up with its queued_at.
        resumed = ahead and saved and state.get("slot_wait_turn") == [prev_queued, prev_since]
        keep = prev_at <= now and (resumed or not prev_since < prev_queued <= now)
    state["slot_wait_since"] = prev_since if keep else now
    state["slot_wait_at"] = now
    if ahead == 0 or resumed:
        # A step back can put the queue entry and the last sample in the future.
        # Bind the start to this entry in the receipt, even if a peer rewrites
        # the queue while the host check runs.
        state["slot_wait_turn"] = [prev_queued, state["slot_wait_since"]]
    else:
        state.pop("slot_wait_turn", None)
    if marker:
        state["slot_wait_head"] = marker
    else:
        state.pop("slot_wait_head", None)
    if priority is None:
        state.pop("slot_wait_play", None)
    else:
        if not keep:
            through = last_edge = priority_at = None
        # Only a fresh start or an exemption covers Plays we couldn't read.
        # Otherwise wait for a readable seat to establish a clock on this boot.
        if observed and (not keep or priority
                         or (paused_at is not None and (not through or observed.boot != through.boot))):
            through = observed
        elif played and (not through or (played.boot == through.boot and played.since > through.since)):
            through = played
        state["slot_wait_play"] = dict(
            edge=paused_at if paused_at or last_edge is None else last_edge, paused=paused,
            priority=priority, priority_at=now if priority else priority_at,
            through=through.line() if through else None, owner=owner,
            since=state["slot_wait_since"], at=now, queued=prev_queued, head=state.get("slot_wait_head"))
    return False


def _claim_slot(state, readings=None, launch=False):
    # AK_MAX_RUNS=0 is the test-suite escape hatch: it disables host gates together.
    ungated = os.environ.get("AK_MAX_RUNS") == "0"
    if state.get("run_depth", 0) or ungated:
        _let_in(state)
        return True
    prev_cause, prev_queued = _wait_cause(state), transitions.first_queued(state)
    if (capture := _active_capture()) is not None and (copied := _copy_for_observe(state)) is not _FAILED:
        capture["state"] = copied
    else:
        capture = None
    green = landing.green_delivery(state.get("waiting_on") or {})
    # Asked before the line is read: a run held for it is in none, and polls by itself.
    if setup := not green and machine_setup.pending(state.get("repo")):
        _held(state, f"waiting for {Path(state['repo']).name}'s setup on this machine", "setup")
    elif state.get("slot_wait_kind") == "setup":
        state.pop("slot_wait_kind")
        state.pop("slot_wait_reason", None)
    if capture is not None:
        capture["census"] = state
    _REFUSAL.seat = None, None, None, None, None
    try:
        holders, ahead, queue, turns = _slot_census(state, green=green)
        seat = _REFUSAL.seat
    finally:
        _REFUSAL.seat = None
        capture and capture.pop("census", None)
    running = len(holders)
    # The host gates judge a stall on this poll's queue. A green going straight in never
    # heads that queue: publishing it there would restart the real wait and record a zero.
    if not green or ahead != 0 or launch:
        # Pause and position cannot show a stale resource refusal. Older peers
        # would turn an unnecessary confirmation marker into a plain veto.
        reason = run_record.text(state, "slot_wait_reason")
        refusal = reason and state.get("slot_wait_kind") != "paused" and not reason.startswith(_SLOT_POSITION)
        at, since, previous, marker = _save_queue(
            running, queue, turns=turns, poller=state.get("run_id"),
            refusal=state if refusal else None)
        prior = prev_cause, prev_queued, previous, seat
    if setup:
        return _record_refusal(state, prior, ahead)
    is_first = not slot_order(state)[0]
    if ahead is None:
        now = time.time()
        state["queued_at"] = now    # it queues on play, and waits for a slot from then on
        state.pop("slot_waited", None)
        state["slot_wait_reason"], state["slot_wait_kind"] = slot_line(ahead), "paused"
        return _record_refusal(state, prior, ahead, now=now)
    if state.get("slot_wait_kind") == "paused":
        state.pop("slot_wait_kind", None)
    # A green delivery only merges a tree its line already checked: it spends no headroom a
    # gate guards, every member behind it in the line waits on it, and the queue's one admission
    # a poll has nothing to pace for it: 47 taking turns there held every other run back for half
    # an hour (30 Oct 2026). Who merges next is the line's order (`deliver.merge_lock`).
    if ahead:
        _REFUSAL.ahead = ahead    # a thread limit is also a "count" wait, even at the front
        _held(state, slot_line(ahead), "count")
        return _record_refusal(state, prior, ahead)
    state.pop("slot_stall", None)
    if capture is not None and not green:
        capture["at"], capture["queue_since"] = at, since
    if not green and not _host_admits(state, readings, is_first, holders):
        return _record_refusal(state, prior, ahead, marker=marker)
    if launch:
        for key in SLOT_WAIT_CLOCK:
            state.pop(key, None)
        return False
    _save_queue(running + 1, _other_waiters(queue, state), let_in=state, turns=turns)
    _let_in(state)
    for key in ("reservation_pending", "slot_wait_reason", "slot_wait_kind"):
        state.pop(key, None)
    return True


def _let_in(state):
    """Marks `state` running as this process.  A lookup that misses proves no other birth: the
    one its receipt holds for this pid stays, or its pinned resume refuses this very process."""
    owner = run_record.process_owner()
    if not owner.get("process_identity") and owner.get("pid") == state.get("pid"):
        owner.pop("process_identity", None)
    state.update(state="running", slot_waiting=False, slot_started_at=time.time(), **owner)
    for key in SLOT_WAIT_CLOCK:
        state.pop(key, None)
    state.pop("resume_from", None)
    handback.clear_launch(state)


def count_wait(run_id, wait, counted, *, kind=""):
    """Add what this process waited since `counted` to its run's history; returns it moved to now.

    `counted` is the wait's start on the wall clock, which keys its one phase row, and the
    monotonic time it is counted up to.  The waiting process counts its own wait as it polls,
    so one that dies loses at most a poll, and no recovery can count time no process spent
    waiting -- nor a clock correction.
    `kind` comes from the last poll's record, so counting opens no run.json behind the first.
    """
    began, since = counted
    now = time.monotonic()
    history.add_wait(run_id, wait, now - since, began=began, kind=kind)
    return began, now


def own_launch(run_dir, state):
    """Unless `state` is this process's queued launch, a stop or a replacement took it: an ending
    this attempt wrote would be theirs, so it stops (`StopRequested`)."""
    if state.get("state") != "queued" or state.get("pid") != os.getpid():
        raise run_record.StopRequested(f"{run_dir.name}: another process owns this launch")


def _valid_idle(r):
    return isinstance(r, host.IdleReading) and all(type(n) is int and n >= 0 for n in r) and r.clk_tck > 0


def _cpu_idle_state(before, after, cpus, step, poll, lo, hi):
    """'wake' for mean idle in [cpus/10, cpus], 'busy' below a tenth, or None if damaged."""
    if not (_valid_idle(before) and _valid_idle(after)) or before.clk_tck != after.clk_tck:
        return None
    dt_ns, di = after.boot_ns - before.boot_ns, after.cpu_idle_ticks - before.cpu_idle_ticks
    if dt_ns <= 0 or di < 0 or not (run_record.finite_number(lo) and run_record.finite_number(hi) and 0 < lo <= hi):
        return None
    elapsed, eps = Fraction(dt_ns, 10**9), Fraction(1, 10**6)
    if not (Fraction(step) / 2 <= elapsed <= Fraction(poll) and Fraction(lo) - eps <= elapsed <= Fraction(hi) + eps):
        return None
    max_ticks = Fraction(str(cpus)) * Fraction(before.clk_tck * dt_ns, 10**9)
    # Linux floors cumulative idle ns per read, so a valid delta is strictly < max_ticks + 1.
    return None if di >= max_ticks + 1 else ("wake" if di * 10 >= max_ticks else "busy")


def _load_state(maximum):
    """'wake' for a one-minute load at or below `maximum`, 'busy' above it, or None if unread."""
    try:
        load = os.getloadavg()[0]
    except OSError:
        return None
    if not (run_record.finite_number(load) and load >= 0):
        return None
    return "wake" if load <= maximum else "busy"


def _memory_state(minimum, peak, starting):
    """Only the physical gates, priced as they were at refusal. Missing data cannot signal relief."""
    free = host.memory_mb("MemAvailable")
    if not host._usable_mb(free):
        return None
    readings = {"free_mb": free}
    if (_free_reason(readings, minimum, starting, peak)[0]
            or _overlap_reason(readings, minimum, peak, starting)[0]):
        return "busy"
    return "wake"


def _measured_limits(readings):
    """A probe must still see every measured limit, even when two in one group are equal."""
    groups = readings.get("memory_groups")
    if not isinstance(groups, (tuple, list)) or not groups or not host._usable_mb(_free_mb(readings)):
        return None
    limits = Counter()
    for row in groups:
        if not (level := _group_level(row)) or not isinstance(row[0], str) or not row[0]:
            return None
        limits[row[0], level[1]] += 1
    for key in ("slice_memory_pressure", "runs_memory_swap_mb", "slice_memory_used_mb", "slice_memory_high_mb"):
        if readings.get(key) is not None:
            if not host._usable_mb(readings[key]):
                return None
            limits[key] = 1
    if unit := host._slice_or_unit_memory(readings):
        limits["unit", unit[1], unit[3]] = 1
    return limits


def _group_state(units, limits, minimum, peak, starting):
    with host.pinned_cgroup():
        readings = _run_readings(shared_memory=True, memory_only=True, units=units)
        # A missing counter can account for the zero. Confirm it in the same slice.
        if (readings.get("runs_memory_swap_mb") == 0
                and host._swap_mb(orch.run_slice_cgroup(), missing=None) != 0):
            return None
    if not (now := _measured_limits(readings)) or not limits <= now:
        return None
    return "wake" if _memory_fits(readings, minimum, peak, starting) else "busy"


def _can_probe():
    return run_record.finite_number(SLOT_POLL) and SLOT_POLL > 0 and waiter.PROBE_PARTS > 1


def _sleep_poll(kind, bound):
    """Return the poll deadline on early relief. A known reservation expiry takes precedence
    over probing for available memory, which like load and CPU is sampled once per step."""
    probe = bound if callable(bound) else None
    if not (_can_probe() and (probe or run_record.finite_number(bound) and bound > 0)):
        return time.sleep(SLOT_POLL)
    if not probe and kind in MEMORY_KINDS:
        deadline = time.monotonic() + SLOT_POLL
        # The wall clock ages a launch and may drift from the one slept by: ask it again.
        while (left := min(STARTING - (time.time() - bound), deadline - time.monotonic())) > 0:
            time.sleep(left)
        return deadline if time.monotonic() < deadline else None
    t0, before, t1 = time.monotonic(), None if probe else host.idle_reading(), time.monotonic()
    deadline, step = t0 + SLOT_POLL, SLOT_POLL / waiter.PROBE_PARTS
    if probe or _valid_idle(before):
        for _ in range(waiter.PROBE_PARTS - 1):
            if deadline - t1 <= step:
                break
            if probe:
                time.sleep(step)
                used = waited = None
            else:
                # Sample builders around the same sleep: unrelated host load can hide their relief.
                used, waited = host.building_cpu(orch.run_slice_cgroup,
                                                 during=lambda: time.sleep(step))
            t2 = time.monotonic()
            if not t1 < t2 < deadline:
                break
            after, t3 = probe() if probe else host.idle_reading(), time.monotonic()
            verdict = after if probe else _cpu_idle_state(
                before, after, bound, step, SLOT_POLL, t2 - t1, t3 - t0)
            if t3 >= deadline or verdict is None:
                break
            if (verdict == "wake" or not probe and verdict == "busy"
                    and run_record.finite_number(used) and run_record.finite_number(waited)
                    and 0 <= waited <= used and used > 0):
                return deadline
            t0, before, t1 = t2, after, t3
    if (remaining := deadline - time.monotonic()) > 0:
        time.sleep(remaining)
    return None


def _take_cpu_handoff(run_id, eligible):
    """The wait cursor and the poll's end a pickup carried across its exec: that end is
    past unless a wake (`_sleep_poll`) cut the poll short."""
    if threading.current_thread() is not threading.main_thread():
        return None, None
    raw = os.environ.pop(_CPU_RETRY_ENV, "").rsplit(" ", 4)
    try:
        vals = [float(x) for x in raw[2:]] if eligible and len(raw) == 5 and raw[:2] == [run_id, str(os.getpid())] else ()
    except ValueError:
        return None, None
    if len(vals) != 3 or not all(run_record.finite_number(x) for x in vals):
        return None, None
    now, (deadline, began, since) = time.monotonic(), vals
    carry = (began, since) if since <= now else None
    keep = min(deadline, now + SLOT_POLL) if run_record.finite_number(SLOT_POLL) and deadline > now else None
    return keep, carry


@contextmanager
def _log_body(run_dir):
    """Positions in the append stream exclude all leading wait receipts, even identical ones."""
    # Keep read-ahead small too: every poll passes the first ordinary line, however long.
    with (run_dir / "log.txt").open("rb", buffering=128) as log:
        # A reservation at EOF looks just like the notice stdout will append after the move.
        fcntl.flock(log, fcntl.LOCK_SH)
        start = 0
        while re.match(rb"waited \d+ min for a slot \(", line := log.readline(128)):
            if not line.endswith(b"\n"):    # a stall can add a long explanation
                log.readline()
            start = log.tell()
        log.seek(start)
        yield log


def log_end(run_dir):
    with _log_body(run_dir) as log:
        return os.fstat(log.fileno()).st_size - log.tell()


def log_since(run_dir, offset):
    with _log_body(run_dir) as log:
        log.seek(offset, os.SEEK_CUR)
        return log.read()


def _prepend_wait_receipt(path, line):
    # Reserve space on the inode shared with stdout. Move only the bytes before
    # our receipt: later appends by the watchdog don't advance this handle's offset.
    receipt = line.encode("utf-8")
    with path.open("r+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        flags = fcntl.fcntl(fh, fcntl.F_GETFL)
        fcntl.fcntl(fh, fcntl.F_SETFL, flags | os.O_APPEND)
        fh.write(receipt)
        fh.flush()
        fcntl.fcntl(fh, fcntl.F_SETFL, flags)
        size = fh.tell() - len(receipt)
        fh.seek(0)
        content = fh.read(size)
        fh.seek(0)
        fh.write(receipt + content)


def wait_for_slot(run_dir, between=None, *, validate=None):
    """Reserve a slot in run.json before work starts; no process-local semaphore can do this.

    `validate` may reject the receipt under both locks before any recovery or claim.
    `between` runs outside the locks after each poll's wait and can also run before the first
    sleep. At the front it may restart the launch on newer code. Behind the first it gets the
    wait cursor and may enter a lightweight waiter (`run.pickup_while_queued`), which counts
    as it waits and hands the count back (`waiter.SLOT_WAIT_ENV`)."""
    def mine(state):
        return state.get("state") == "running" and state.get("pid") == os.getpid()

    ordinary_launch = between is not None and validate is None
    live_retry = between is None and validate is not None

    def redress(state):
        if live_retry:
            # A live retry never execs, so keep slow tmux handoffs off the retrying thread.
            if run_record.text(state, "launched_session"):
                handback.redress_run(run_dir)
        else:
            handback.redress_seat(state.get("launched_session"))

    def pick_up(waiting_behind):
        # A pickup at the front execs this launch again: what it waited so far and when the
        # poll ends go along, or the time it spends picking up is counted by no process.
        # The waiter counts by itself, but a poll a wake cut short still ends when it did.
        handoff = (threading.current_thread() is threading.main_thread()
                   and (not waiting_behind or retry_deadline is not None))
        if handoff:
            ends = counted[1] if retry_deadline is None else retry_deadline
            os.environ[_CPU_RETRY_ENV] = f"{run_dir.name} {os.getpid()} {ends} {counted[0]} {counted[1]}"
        try:
            between(counted if waiting_behind else None)
        except run_record.StopRequested:
            handoff and os.environ.pop(_CPU_RETRY_ENV, None)
            raise
        handoff and os.environ.pop(_CPU_RETRY_ENV, None)

    first_poll = True
    handed = os.environ.pop(waiter.SLOT_WAIT_ENV, "").split()
    # back from the waiter: it waited behind the first, uncounted since `counted`
    behind = len(handed) == 2
    # and it announced this wait before it went there, so its log and its seat's bar say it
    # already: every waiter comes back when the install moves, and a bar job is a whole ak
    announced = behind
    wait_kind = None
    refusal = bound = None
    retry_deadline, carried = _take_cpu_handoff(run_dir.name, between is not None)
    counted = tuple(map(float, handed)) if behind else carried
    if behind and between is not None and behind_first(run_dir.name):
        # back only as the install moved: back to the waiter, or every waiter polls under the lock
        pick_up(True)
    while True:
        if not first_poll:
            wake_bound, bound = bound, None
            if retry_deadline is not None:
                remaining, retry_deadline = retry_deadline - time.monotonic(), None
                if remaining > 0:
                    time.sleep(remaining)
            elif live_retry and ahead and _can_probe():
                # A live retry cannot exec the waiter. Probe from the place that made us
                # wait: rereading it here could miss a promotion that just happened.
                retry_deadline = waiter.sleep_poll(config.RUNS / ".slots.queue", run_dir.name,
                                                   SLOT_POLL, SLOT_POLL, ahead)
            else:
                # Another launch may have moved ahead while we announced the wait.
                if refusal in MEMORY_KINDS and callable(wake_bound) and behind_first(run_dir.name):
                    wake_bound = None
                retry_deadline = _sleep_poll(refusal, wake_bound)
            if wait_kind == "paused" and not behind:
                counted = time.time(), time.monotonic()
            else:
                # Like the lightweight waiter, charge no poll to a launch taken during the sleep.
                with run_record.recovery_lock(run_dir) if validate else nullcontext():
                    if validate:
                        validate(run_record.read_state(run_dir) or {})
                    counted = count_wait(run_dir.name, "slot", counted, kind="count" if behind else wait_kind or "")
            ahead = behind_first(run_dir.name)
            if between is not None:
                pick_up(bool(ahead))
            if ahead:
                behind = True
                continue
        # Entering the pinned checkout keeps the pid and slot but loses the parsed records.
        # The first read only suggests skipping the inventory. Both locks decide ownership.
        if first_poll and mine(run_record.read_state(run_dir) or {}):
            with slot_lock(run_dir):
                state = run_record.read_state(run_dir) or {}
                if mine(state):
                    if validate is not None:
                        validate(state)
                    return state
        with admission(run_dir):
            state = run_record.read_state(run_dir) or {}
            if validate is not None:
                validate(state)
            if mine(state):
                return state
            if first_poll and state.get("state") != "queued" and not run_record.process_active(state):
                # drive also accepts a saved receipt directly (the job/recovery API).
                state.update(run_id=run_dir.name, state="queued", slot_waiting=True,
                             queued_at=time.time(), **run_record.process_owner())
                state.setdefault("run_depth", gitcall.run_depth())
                # A new queue episode starts with no memory of the last one's wait.
                for key in ("slot_waited", "slot_wait_reason", "slot_wait_kind", *SLOT_WAIT_CLOCK):
                    state.pop(key, None)
                handback.clear_launch(state)
                run_record.save_state(run_dir, state)
            own_launch(run_dir, state)
            if first_poll:
                # what held the launch before this process took it up: its launcher, a pickup
                wait_kind = state.get("slot_wait_kind")
            if behind:
                # The polls it skipped were count waits.
                state.update(slot_waited=True, slot_wait_kind="count")
                wait_kind = "count"
                behind = False
            first_poll = False
            _REFUSAL.kind = _REFUSAL.bound = _REFUSAL.probe = _REFUSAL.ahead = None
            try:
                admitted = claim_slot(state)
            finally:
                refusal, bound, ahead = _REFUSAL.kind, _REFUSAL.probe or _REFUSAL.bound, _REFUSAL.ahead
                _REFUSAL.kind = _REFUSAL.bound = _REFUSAL.probe = _REFUSAL.ahead = None
            if admitted:
                run_record.save_state(run_dir, state)
                break
            if not (ordinary_launch or live_retry and refusal == "cpu"):
                bound = None
            # Admission clears the kind, so the receipt below reads this copy.
            wait_kind = state.get("slot_wait_kind") or (None if wait_kind == "paused" else wait_kind)
            run_record.save_state(run_dir, state)
        if not announced:
            try:
                note = slot_note(state)
            except (run_record.StopRequested, gitcall.Stopped):
                raise
            except Exception:
                note = "waiting for a slot"
            print(note, flush=True)
            redress(state)
            announced = True
            counted = counted or (time.time(), time.monotonic())
            if (between is not None and refusal == "count" and state.get("process_identity")
                    and behind_first(run_dir.name)):
                pick_up(True)
    if counted and wait_kind != "paused":
        count_wait(run_dir.name, "slot", counted, kind=wait_kind or "")
    if state.get("slot_waited"):
        minutes = max(0, int((time.time() - state["queued_at"]) / 60))
        kind = wait_kind or "count"
        stall = f" · {state['slot_stall']}" if state.get("slot_stall") else ""
        line = f"waited {minutes} min for a slot ({kind}){stall}\n"
        _prepend_wait_receipt(run_dir / "log.txt", line)
        print(line.rstrip(), flush=True)
    redress(state)
    return state


def gate_lock(repo, slot):
    """The lock file of one host-wide heavy-suite turn; `repo` is ignored.

    Turns were per repository, one set of slot files per main checkout.  Only the
    heavy suite takes one now, counted host-wide, so every suite meets on the same
    files whichever repository it checks.  The argument stays so old callers still
    pass it.
    """
    return config.RUNS / f".heavy-{slot}.lock"


def _heavy_max_existing():
    """Highest heavy-slot index with a lock file on disk, or -1 when none do.

    Slot files persist once opened, so a limit that shrinks leaves its higher
    files behind -- and the suites still holding them.  A waiter that only opens
    its new prefix would never see those holders and would admit over them.
    """
    try:
        best = -1
        for path in run_record.runs_entries(".heavy-", ".lock"):
            try:
                idx = int(path.name[len(".heavy-"):-len(".lock")])
            except ValueError:
                continue
            if idx > best:
                best = idx
        return best
    except OSError:
        return -1


def _cpu_peers(owned=()):
    # Even a shared probe makes a free turn look taken to a grant. These hints
    # can be skipped if the pool is empty or admission is busy.
    if count := _heavy_max_existing() + 1:
        with suppress(OSError), _place_costs(wait=False):
            return {c[2] for c in _held_prices(count, owned=owned).values() if c and c[2]}
    return set()


def _heavy_held(since=math.inf):
    """What one piece of each held turn's holder costs (`_held_cost`), including high slots left
    by a larger limit."""
    with _place_costs():
        return list(_held_prices(_heavy_max_existing() + 1, since=since).values())


def _held_prices(count, vouched=False, since=math.inf, owned=(), settled=False):
    """{index: what one piece of its holder costs (`_held_cost`)} for each of the first `count`
    turns held by others, read inside `_place_costs`; `vouched`, None for one no holder vouches for
    (`_vouch`) or whose file cannot be read or is gone: its holder may run on; `settled`, also for one not surely granted, and its last
    piece started, a poll before `since`, its memory measured or not.

    Slot files persist after their suites finish; only a lock still held counts.
    Probe existing files without creating any, so status never grows the pool.  One is open at a
    time, its price read through the handle that probed it: a check's own turn files can fill the
    descriptor table, and a price left unread counted a 4,500 MiB holder at the reader's 500.  A
    reader's shared lock, as NFS refuses an exclusive one on a handle that cannot write.
    """
    held = {}
    for index in range(count):
        try:
            path = gate_lock(None, index)
            if str(path) in owned:    # closing even a reader drops our record lock (`_vouch`)
                continue
            with path.open("r") as slot:
                try:
                    fcntl.flock(slot, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    at = _stamp(slot) if settled else 0
                    held[index] = (None if vouched and not _vouched(slot)
                                   or settled and (at is None or at / 1e9 >= since - GATE_POLL)
                                   else _held_cost(slot, since))
        except OSError:
            if vouched:
                held[index] = None
    return held


@contextmanager
def _place_costs(wait=True):
    """Held host-wide while a check reads what held turns cost, or takes turns and says what they
    cost (`_say_cost`): a turn taken but not yet said would read as one on older code, at the
    reader's cost, and a check reading it admitted 11 places on 8 cores beside 4 at 2 cores.
    Whether a spare check fits is asked under it too (`spare_capacity`)."""
    config.RUNS.mkdir(parents=True, exist_ok=True)
    with (config.RUNS / ".heavy-costs").open("a") as costs:
        fcntl.flock(costs, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _measured(cost):
    return not isinstance(cost[1], _Estimate)


def _stamp(slot):
    """The mtime of the turn file `slot` in ns, or None where it cannot be read."""
    with suppress(OSError):
        return os.fstat(slot.fileno()).st_mtime_ns


def _say_cost(slot, cost, start=False):
    """Write `cost`, (cpus, mem_mb) of one piece run on the held turn `slot`, whether its memory
    was measured, and the cgroup this process runs in, into its lock file, inside `_place_costs`.

    Each holder writes on taking a turn and only a held turn is read: the lock says whether its
    holder lives, the text what it costs.  A failed write costs the count's accuracy, never the
    check.  Returns whether the holder vouches for what the file says now (`_vouch`).
    """
    whole = False
    try:
        group = host.process_cgroup()
        said = json.dumps({"cpus": cost[0], "mem_mb": cost[1], "measured": _measured(cost),
                           "cgroup": group and str(host.cgroup_path(group))}).encode()
        kept = None if start else _stamp(slot)
        try:    # unbuffered: a refused write leaves no bytes to land once the lock is gone
            os.ftruncate(slot.fileno(), 0)
            while said and (written := os.write(slot.fileno(), said)):
                said = said[written:]
            whole = not said
        finally:    # a price alone starts nothing: the mtime says when the turn or a piece did
            if kept is not None:
                os.utime(slot.fileno(), ns=(kept, kept))
    except OSError:
        pass
    return _vouch(slot, whole)


def _vouch(slot, whole):
    """Lock the first byte of the held turn `slot`'s file while its text is `whole`, its holder's
    own price, and unlock it otherwise; returns whether it is locked.

    A price outlives a holder that died and a write that failed, so its text alone does not say
    whose it is.  A process's record lock goes with it, never meets the turn's own flock, and
    goes when the process closes any handle of the file, which is how one that will not unlock
    is dropped.  A status read here drops it too: the price is then unknown to a spare check,
    the only one that asks.
    """
    with suppress(OSError):
        if whole:
            fcntl.lockf(slot, fcntl.LOCK_EX | fcntl.LOCK_NB, 1)
        else:    # the whole file: a part of one could need memory for what it leaves
            fcntl.lockf(slot, fcntl.LOCK_UN)
        return whole
    with suppress(OSError):
        os.close(os.dup(slot.fileno()))
    return False


def _vouched(slot):
    """Whether a process, this one included, vouches for the price in `slot` (`_vouch`).  Only a
    lock of that one byte does: NFS shows a turn's flock as one of the whole file."""
    if not hasattr(fcntl, "F_OFD_GETLK"):
        return False
    lock = struct.Struct("hhqqi0q")    # struct flock: type, whence, start, length, pid
    kind, _, *byte, _ = lock.unpack(fcntl.fcntl(
        slot, fcntl.F_OFD_GETLK, lock.pack(fcntl.F_WRLCK, os.SEEK_SET, 0, 1, 0)))
    return (kind, byte) == (fcntl.F_WRLCK, [0, 1])


def _unlock(slot):
    """Let the held turn `slot` go, its price no longer vouched for before another can take it."""
    _vouch(slot, False)
    fcntl.flock(slot, fcntl.LOCK_UN)


def _unseen(at, since):
    """Whether a turn granted, or a piece started, at `at` (`_stamp`) shows its memory in no sample
    begun at `since` yet: that takes a poll.  One a poll ahead is from before the clock was set back."""
    return at is None or since - GATE_POLL < at / 1e9 < time.time() + GATE_POLL


def _held_cost(slot, since):
    """What one piece of the holder of the turn open at `slot` costs, the cgroup it runs in
    (`_say_cost`) and the MiB a sample begun at `since` may not show yet, or None where the file
    says nothing: a holder on code from before 11 Nov 2026.
    One on code from before groups names no cgroup: None in its place.

    For a poll from its turn's grant or its own start, the file's mtime (`_unseen`), a measured
    piece's memory counts beside what the sample shows: without it two holders each took two turns
    at 500 MiB in the same 1,050 free.  An mtime unread may be new."""
    try:
        said = json.load(slot)
    except (OSError, ValueError):
        said = None
    said = said if isinstance(said, dict) else {}
    cost, group = (said.get("cpus"), said.get("mem_mb")), said.get("cgroup")
    if not all(map(_a_cost, cost)):
        return None
    starting = said.get("measured") is True and _unseen(_stamp(slot), since)
    return (*cost, Path(group) if isinstance(group, str) and group and "\0" not in group else None,
            cost[1] if starting else 0)


def _starting_mb(costs):
    """The MiB these turns may yet take of the live room (`_held_cost`); a bare price says none."""
    return sum(sum(cost[3:]) for cost in costs if cost)


def _first_landing_wait(run_dir):
    """This run's first landing wait, or None when it never looked for a landing turn.

    The start lives beside the record, not in it: a whole-record save of the loop's
    own state would wipe it from run.json between two laps, and the next lap would
    count from itself instead.  `land` clears it for a fresh landing and when the
    landing ends.
    """
    try:
        return float((Path(run_dir) / "landing_since").read_text().strip())
    except (OSError, ValueError):
        return None


def _seed_landing_wait(run_dir, since):
    """Start this run's first landing wait at `since`; without the marker it still ranks."""
    try:
        (Path(run_dir) / "landing_since").write_text(repr(since))
    except OSError:
        pass


def clear_landing_wait(run_dir):
    """A fresh or finished landing counts from its own first wait."""
    try:
        (Path(run_dir) / "landing_since").unlink(missing_ok=True)
    except OSError:
        pass


def mark_gate_wait(run_dir, of, since=None):
    """Put `waiting for a heavy suite turn` on the record, or take it off (`of` None).

    `of` names the repository, though turns are host-wide. Return the rank, or None
    when no wait was recorded. A lander ranks by its first wait (`landing_wait`).
    A suite asking for more turns keeps its admission rank in `since`, so only
    the display uses `wait_since` when the current wait began later.
    """
    if not since:
        since = now = time.time()
    else:
        try:
            now = time.time()
        except (run_record.StopRequested, gitcall.Stopped):
            raise
        except Exception:
            now = None    # Losing the display clock must not cost a piece its rank.
    try:
        with run_record.record(run_dir) as state:
            if not state or state.get("state") != "running":
                return None
            if not of:
                state.pop("gate_turn", None)
                return None
            turn = state["gate_turn"] = {"pid": os.getpid(), "of": str(of), "since": since,
                                         "by_seat": True}
            if now is None or (run_record.finite_number(since) and since < now):
                turn["wait_since"] = now
            if state.get("landing"):
                turn["landing"] = True
                first = _first_landing_wait(run_dir)
                if first is not None:
                    return first
                _seed_landing_wait(run_dir, since)
            return since
    except OSError:
        pass            # an unmarked record costs a status line, never the turn
    return None


@contextmanager
def landing_wait(landing, since=None, run_id=None, line=False, holds=None):
    """While a landing suite waits for a heavy turn it holds a file of its own.

    The file says when its wait began, for which run, the name of the `line` whose own check it
    is, if it is one's, and whether its check `holds` a turn already, so landing waits rank
    among themselves and ahead of every round check (`_gate_waiter_before`); None says nothing
    of turns held, as a file from before 12 Nov 2026 does.  A wait for a first turn holds none and a
    suite's for more always holds one, so what the file says stays true for as long as it lives.
    The line's checkers mark no member's record.  The kernel lets go with the holder, so a dead
    waiter holds nobody back.
    """
    if not landing:
        yield
        return
    config.RUNS.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
    draft, path = config.RUNS / f".landing-draft-{token}", config.RUNS / f".landing-wait-{token}"
    with draft.open("w") as fh:
        # Locked before it takes its name: a file under that name is never an unheld live one.
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps({"since": since, "run_id": run_id or "", "line": line,
                             "holds": holds, "by_seat": True}))
        fh.flush()
        draft.rename(path)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)


def _still_landing(context):
    """Whether the line still holds the member a checker's wait is for, or one that waits for a
    check, as none starts there before this one ends; True without a line.

    A stopped or departed member leaves `landing.line`, and a check nobody there waits for is no
    longer finished work: it must not hold back every round check for its turn.
    """
    line = (context or {}).get("line")
    if not line:
        return True
    return any(directory.name == context.get("run_id") or landing.unchecked(state["waiting_on"])
               for directory, state in landing.line(config.RUNS / line)) or any(
        # merged ahead of the suite, which the line still owes it
        merge["run"] == context.get("run_id") for merge in behind.owed(config.RUNS / line))


def _landing_waiters():
    """The live landing waits as (the line it is the check of, falsy for a run's own, whether it
    holds a turn, since, run id, whether its waiter ranks by seats too); a dead waiter's file
    goes, unreadable is none, one from before line checks were marked is a run's own, and one
    from before 12 Nov 2026 holds None (`landing_wait`)."""
    found = []
    for path in run_record.runs_entries(".landing-wait-"):
        try:
            with path.open() as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    wait = json.loads(fh.read())
                    found.append((wait.get("line", False), wait.get("holds"), float(wait["since"]),
                                  str(wait["run_id"]), wait.get("by_seat") is True))
                    continue
                path.unlink(missing_ok=True)     # its holder is gone
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return found


def gate_turn_note(state):
    """`waiting for a heavy suite turn` while a run waits in `gate_turn`, else ""."""
    turn = state.get("gate_turn")
    if (state.get("state") != "running" or not isinstance(turn, dict)
            or turn.get("pid") != state.get("pid")):
        return ""
    return "waiting for a heavy suite turn"


def _first_waits(run_id, line):
    """Whether a seat marked first waits for the check of the line named `line`, when a change
    from one waits there, or else of the run `run_id`, when launched from one."""
    if line:
        return landing.first_waits(config.RUNS / line)
    return transitions.launched_first(
        run_id and run_record.read_state(config.RUNS / run_id) or {})


def _gate_waiter_before(repo, exclude, since, is_landing=False, line=False, holds=None):
    """Whether a live heavy-suite waiter ranks before this gate; `repo` is ignored.

    Turns were per repository and only a waiter of the same main checkout counted.
    They are host-wide now, so every live waiter counts whichever repository it
    checks.  A check a seat marked first waits for (`_first_waits`) goes before every other, and
    among either kind rank is a line's own check (`line`), then a run's own landing check (a
    fork's, which no line checks), then any round check; within each the longest wait, then the
    run id, but between two waits that do not say whether their checks hold a turn (`holds`),
    those holding none go first and never hold each other back.
    `--first` plays no part, or loop repairs starve every other suite under load.  A landing
    wait -- a run's, or the line checker's that marks no record -- ranks by its own file
    (`landing_wait`), whose start is the one its waiter ranks itself by: a lander's counts
    from its first landing wait, not from the lap.
    A record's landing mark ranks only a lander with no live file, one still on code
    from before the files, by the start of its first landing wait; a mark from before
    landers ranked carries no landing and reads as a round check.  A mark
    whose process is gone, or whose pid no longer matches its record -- a kill or
    a resume left it behind -- holds nobody back.
    """
    # Owner, 29 Oct 2026: a line's own check goes first.  The line is where a repository's
    # changes land one at a time, so its wait delays every change behind it, while a run's
    # check before it joins the line only spares the line a red.
    # Owner, 21 Dec 2026: "always the first session gets  all hardware requirements it needs, if
    # some is left then the seconds gets some".  So the mark ranks outside that order.  It is read
    # at each look, by both sides alike, and only for a wait that says its waiter does the same
    # (`by_seat`): one on code from before would give way to a line's check that gave way to it.
    marked = any(map(config.seat_first, config.session_records().values()))
    me = (not (marked and _first_waits(exclude, line)),
          not is_landing, not line, holds, since, exclude or "")
    # A run that left its line can wait for its own check beside the line's check of it: two waits.
    filed = _landing_waiters()
    waits = [(not (marked and by_seat and _first_waits(run_id, of)), False, not of, *wait, run_id)
             for of, *wait, run_id, by_seat in filed if (run_id, of) != (exclude, line)]
    # Reading every run on the machine takes seconds cold.  A record ranks (its seat, not landing,
    # True) and cuts only waits of those three fields, so with no seat marked it decides nothing
    # for a line's check, and never for a waiter a file ranks behind by its first three.
    if any(wait[:3] < me[:3] for wait in waits):
        return True
    filed = {run_id for *_, run_id, _ in filed}
    for directory, other in run_record.unended() if marked or me[1:3] >= (False, True) else ():
        if directory.name == exclude and not line or other.get("state") != "running":
            continue
        turn = other.get("gate_turn")
        if not isinstance(turn, dict) or turn.get("pid") != other.get("pid"):
            continue
        if not _verified_active(other):
            continue
        landing = bool(turn.get("landing"))
        if landing and directory.name in filed:
            continue
        waited = _first_landing_wait(directory) if landing else turn.get("since")
        if not isinstance(waited, (int, float)) or isinstance(waited, bool):
            waited = turn.get("since") if landing else 0
            if not isinstance(waited, (int, float)) or isinstance(waited, bool):
                waited = 0
        waits.append((not (marked and turn.get("by_seat") and transitions.launched_first(other)),
                      not landing, True, None, waited, directory.name))
    # 10 Nov 2026: a small line's check, its red target's repair, whose suite runs in a minute,
    # held no turn for two hours behind two older lines' checks waiting for first turns that fit
    # neither, then for more turns for their pieces.  So in a rank, one holding none goes before
    # one asking for more, and two holding none never hold each other back: each takes a turn as
    # soon as one fits it.  The longest wait still decides each turn past a check's first; a
    # share by turns held would need a count that its stale copies rank wrong.  A wait that does
    # not say -- a record's mark, a file from before 12 Nov 2026 -- ranks, and is ranked against,
    # by its start alone, as its own waiter reads it.  So such waits cut a rank by start, and turns
    # held order only waits between the same two cuts: across one, a check asking for more yielded
    # to a younger one holding none, that one to the older wait on older code between them, and
    # that one to the first, and nobody took the free turn.
    def place(wait):
        rank, holds, start = wait[:3], wait[3], wait[4:]
        cuts = sum(other[:3] == rank and other[3] is None and other[4:] < start
                   for other in (me, *waits))
        return (*rank, cuts, 0) if holds is False else (*rank, cuts, 1 if holds else 2, *start)
    return any(place(wait) < place(me) for wait in waits)


def _home_tests():
    """Whether this host's own work marks (`machines.work`) include `tests`."""
    try:
        return "tests" in machines.work(machines.HERE)
    except config.Error:    # a config.toml mid-edit fails no suite: it runs here as today
        return True


class _Pieces:
    """A sharded suite's pieces not yet run, by index, each taken by the next place to free, a
    turn here or a VM on a machine; one a machine had no room to start (`helper.FULL`) waits for
    the next place, one it lost (`helper.GONE`) for the next but the VMs of the suite there that
    lost it.  With `defer` (this host's work marks lack `tests`), a place here takes no waiting
    piece but an early repeat while a place on another machine is live."""

    def __init__(self, which, defer=False):
        self.waiting, self.lost, self.out, self.there, self.defer = list(which), {}, {}, 0, defer
        self.cond, self.hold = threading.Condition(), None
        self.red, self.early, self.stopped, self.held = None, None, False, False
        self.pause_early, self.pausing = None, False
        self.green = False    # the named go passed and its whole replay can still compete

    def sendable(self, alias=None):
        """Those a machine asked now may take: an early repeat runs here alone (`repeat`)."""
        return [index for index in self.waiting
                if index != self.early and alias not in self.lost.get(index, ())]

    def mine(self, there, *, paused=True):
        if self.held:
            return []
        if not there:
            if paused and self.pausing:
                return []
            return sorted((index for index in self.waiting
                           if index == self.early or not (self.defer and self.there)),
                          key=lambda index: index != self.early)
        return self.sendable(there)

    def useful(self, alias, times, preparations):
        """Estimate the same pull on a snapshot. A reservation that lost a piece skips
        that one but can still take the next in queue order."""
        with self.cond:
            waiting = self.mine(alias)
            if not waiting:
                return False
            places = [(there, set(mine)) for there in self.out.values()
                      if (there or not self.defer) and (mine := self.mine(there, paused=False))]
        try:
            first = preparations[alias] + times[alias]
            seconds = [times[history.machine_name(there)] for there, _ in places]
        except KeyError:
            return True
        finishes = seconds.copy()
        for index in waiting:
            when, place = min(((finishes[i], i) for i, (_, mine) in enumerate(places)
                               if index in mine), default=(first, None))
            if when >= first:    # no eligible place finishes this piece strictly earlier
                return True
            finishes[place] += seconds[place]
        return False

    def next(self, ended, there):
        """(the next piece, its turn here or True, whether a place here took it while each
        place there was taken), or None once none may come for this place."""
        while True:
            with self.cond:
                while ((not there or self.held) and not self.mine(there)
                       and (self.waiting or self.out) and not ended()):
                    self.cond.wait(GATE_POLL)
                if ended() or not self.mine(there):
                    if there:
                        self.there -= 1
                        self.cond.notify_all()
                    return None
            mine, full = [], False

            def claim():
                nonlocal full
                with self.cond:
                    mine[:] = self.mine(there)[:1]
                    if mine:
                        self.waiting.remove(mine[0])
                        if mine[0] != self.early:    # only first goes keep places waiting
                            self.out[mine[0]] = there
                        elif (self.pause_early and not there and self.hold
                              and self.out and self.waiting and self.pause_early()):
                            # Pause new local originals while this retry overlaps running ones.
                            self.pausing = True
                        full = not there and self.there > 0
                        self.cond.notify_all()    # the suite's wait for a turn here may end
                return mine

            turn = True if there or not self.hold else self.hold.take(
                lambda: ended() or not self.mine(None), wanted=lambda: len(self.mine(None)),
                claim=claim, claims=self.cond)
            if turn is True:
                claim()
            if mine:
                self.spare()    # it may have been the last to start
                return mine[0], turn, full
            self.give(turn)

    def give(self, turn):
        """`turn` back to the hold, where the suite's next piece takes it."""
        if turn is not True:
            self.hold.give(turn)
        self.spare()

    def spare(self):
        """Once no piece waits for a turn here none is left to take one: the host has those no
        piece runs on, but the one the suite keeps until it ends (`_GateHold.shed`)."""
        if not self.hold:
            return
        with self.cond:
            if not self.mine(None) and self.hold.shed() and self.waiting:
                self.hold.uneven = True

    def done(self, index, back, turn, there, repeat=False):
        """`back`, the exit of a piece `there` gave back, ends that place there."""
        with self.cond:
            del self.out[index]
            if self.pausing and not self.out:
                self.pausing = False
            if repeat and self.red is None:
                self.red = index
            if back:
                if not self.stopped:
                    self.waiting.insert(0, index)
                if back in helper.GONE:    # lost, not turned away before its VM started
                    self.lost.setdefault(index, []).append(there)
                self.there -= 1
            # Reserve at most one repeat, the first red's, once another piece waits, before giving
            # the turn back wakes its taker.
            if self.early is None and self.red is not None and self.waiting:
                self.early = self.red
                self.waiting.insert(0, self.red)
            self.cond.notify_all()
        self.give(turn)

    def retry(self, index, ended):
        """After the last start, give other waiters a full poll on the returned turn.
        Ask once for isolation of `index`, or with None for its whole replay after a pass.
        Leave the repeat off the queue so every other turn still goes straight back."""
        def closed():
            return self.stopped or not self.out or self.waiting or self.there or (
                index is not None and self.early is not None)

        def claim():
            if closed():
                return False
            self.early = self.red
            return True

        with self.cond:
            eligible = self.green if index is None else self.red == index
            if not eligible or closed():
                return None
            self.green = False    # just one returned turn gets to ask
            if self.cond.wait_for(closed, GATE_POLL):
                return None
        return self.hold.take(lambda: closed() or ended(), claim=claim, claims=self.cond,
                              fresh=True)

    def hold_back(self, held):
        with self.cond:
            self.held, self.pausing = held, False
            self.cond.notify_all()

    def clear_pause(self):
        with self.cond:
            if self.pausing:
                self.pausing = False
                self.cond.notify_all()

    def stop(self):
        """Start none of those still waiting, nor one a machine gives back later (`done`);
        those started end as they would."""
        with self.cond:
            self.waiting, self.stopped, self.pausing = [], True, False
            self.cond.notify_all()


class _GateHold:
    """Held turns: the open slot files and those this thread locked.

    The hold owns its files rather than the frame that waited for them, so a fixer
    or a reviewer lets it go from inside the frame that took it.  Releasing unlocks
    the slot and closes the files, as leaving the frame would have.
    A sharded suite has `pieces` places here, the derived limit it was admitted at by `cost`,
    one piece's, which cut it; each piece takes a turn of its own (`take`), so its pieces at once
    are its turns, and turns the host frees join the hold while a piece waits for one (`more`).
    """

    def __init__(self, files, slots, context=None, pieces=None, more=None, queued=None,
                 cost=None, landing_since=None, stamp=False, give_back=None):
        self.landing_since, self.stamp, self.give_back = landing_since, stamp, give_back
        self.files, self.slots, self.context = files, slots, context
        self.pieces, self.more, self.queued, self.cost = pieces or len(slots), more, queued, cost
        self.idle, self.waiting, self.uneven, self.shown = list(slots), 0, False, False
        self.looks = set()    # turns whose grant answers for no further piece (`take`)
        # A turn a piece gives back wakes the piece taking at once, not at the next poll.
        self.lock, self.taking, self.queue = threading.Condition(), threading.Lock(), ExitStack()
        self.publish = check_activity.on_child.get()    # take() runs on the piece threads

    def suite(self, cost):
        """Admit pieces again after `alone` or a change in their cost. Each held turn says
        that cost (`_say_cost`), and those free now join the hold. A hold taken for no pieces
        has no way to ask for them (`more`) and stays one place."""
        if self.more and (cost != self.cost or _measured(cost) != _measured(self.cost)):
            # The costs lock itself can take the last descriptor.
            with host.pinned_cgroup(), _place_costs():
                self.cost = cost
                self.looks.update(self.slots)    # granted at another price
                for slot in self.slots:
                    _say_cost(slot, cost)
            freed, self.pieces = self.more(self.slots, len(self.idle), cost)
            self.slots += freed
            self.idle += freed

    def take(self, stopped, wanted=None, claim=lambda: True, claims=None, *, fresh=False):
        """A held turn no other piece runs on, or None once `stopped()` or none `claim()`s it;
        `give` it back. With `fresh`, try once for a newly admitted turn and give it back
        if room is lost. A busy claim lock still gets the ordinary retry.

        One piece takes at a time, and `claim()`s its turn, under the hold's lock, before the
        next looks: one claimed after read as still waiting, and the next asked the host for a
        turn for it, holding one no piece ran on until it shed it.  While any piece waits, the
        suite is one waiter holding turns, at the place it was admitted at (`queued`), and the
        piece taking asks the host for the turns freed since (`more`), keeping one for each of
        the `wanted()` pieces that wait for one, its own among them until it has it: the others go
        at once to the next holder in rank.  The place in line lasts from one piece to the next
        while any is wanted: given up between two, a check behind it took a turn they waited for.
        Beside a piece of its own it takes an idle turn only while CPU and memory still fit
        one more piece (`_piece_fits`), a free core only until `CORE_WAIT`. The first piece on a
        turn asks for neither while every other holder still counts the turn's price (`_held_cost`),
        as the count that granted it stands: with half a minute each, the last of 11 started after
        five. A later one asks, as the mtime then dates the last piece, not the grant. It waits for
        room without joining the host's line, since it already holds a turn. The next piece looks
        once this one has its turn, as a piece shows its threads only in a later look.  A turn
        joining mid-suite, or one left idle for room, leaves the suite's pieces at once `uneven`.  A taker that exits
        without claiming a turn sheds any idle surplus before releasing `taking`, retaining one
        turn for the suite.
        A turn tries `claims`, which a stop check may hold, then `.heavy-costs`, waiting for either
        holding no lock, line or descriptor a stop check needs; claimed, its mtime is its start.
        """
        slot = None
        wanted = wanted or (lambda: int(slot is None))
        blocked = check_activity.Placement(self.publish)
        with self.lock:
            self.waiting += 1
        try:
            while not self.taking.acquire(timeout=0 if fresh else GATE_POLL):
                if fresh or stopped():
                    return None
            try:
                freed = ()
                fits = running_at_check = busy = since = None
                while not stopped():
                    if fresh and fits is False:
                        return None
                    if busy:    # waited for out of `self.lock`, then all is looked at afresh
                        busy()
                    with self.lock:
                        # A stop may have landed while waiting for `self.lock`.
                        if stopped():
                            return None
                        running, busy = len(self.slots) - len(self.idle), None
                        cost, idle, looked, fits = self.cost, bool(self.idle), fits, None
                        if fresh and idle and self.idle[-1] not in freed:
                            return None    # a sibling returned it during admission
                        granted = (_stamp(self.idle[-1])
                                   if idle and cost and self.stamp and _measured(cost)
                                   and self.idle[-1] not in self.looks else None)
                        if idle and (looked or not cost or not running
                                     or granted is not None and _unseen(granted, time.time())):
                            with ExitStack() as held:
                                if claims and not claims.acquire(blocking=False):
                                    busy = lambda: claims.acquire() and claims.release()
                                elif claims:
                                    held.callback(claims.release)
                                if self.stamp and not busy:
                                    try:
                                        held.enter_context(_place_costs(wait=False))
                                    except BlockingIOError:
                                        busy = lambda: time.sleep(min(GATE_POLL, 0.05))
                                    except OSError as exc:    # its fd still stamps, unlocked
                                        if exc.errno not in (errno.EMFILE, errno.ENFILE):
                                            raise
                                if not busy:
                                    if claim():
                                        slot = self.idle.pop()
                                        self.looks.add(slot)
                                        if self.stamp:
                                            try:
                                                os.utime(slot.fileno())    # its piece starts now
                                            except OSError:    # its file would say it settled
                                                _vouch(slot, False)
                                    return slot
                            self.queue.close()    # with a turn it waits out of line
                            self.shown = False
                            continue
                        if looked is False:
                            self.uneven = True
                            self.queue.close()
                            self.shown = False
                            # A sibling finishing during the look already sent its wakeup.
                            if running == running_at_check:
                                blocked(True)
                                self.lock.wait(GATE_POLL)
                            continue
                        if not idle:
                            if self.queued and not self.shown:
                                self.queue.enter_context(self.queued())
                                self.shown = True
                    if idle:
                        running_at_check = running
                        now = time.monotonic()
                        if since is None:
                            since = now
                        fits = _piece_fits(*cost, self.landing_since,
                                           waited=now - since >= CORE_WAIT)
                        continue
                    if cost and not (fresh and freed):
                        freed = self.more(self.slots, len(self.idle), cost)[0]
                        with self.lock:
                            self.slots += freed
                            self.idle += freed
                        if freed:
                            self.uneven = True
                            self.shed(wanted())
                            continue
                    if fresh:
                        return None
                    with self.lock:
                        if stopped():
                            return None
                        if not self.idle:
                            blocked(True)
                            self.lock.wait(GATE_POLL)
                return None
            finally:
                try:
                    if slot is None:
                        self.shed()
                finally:
                    self.taking.release()
        finally:
            with self.lock:
                self.waiting -= 1
                if not self.waiting and (slot is None or not wanted()):
                    self.queue.close()
                    self.shown = False
            blocked(False)

    def give(self, slot):
        if slot is not None:
            with self.lock:
                self.idle.append(slot)
                self.lock.notify_all()    # a place waiting for a turn sees the list end

    def shed(self, wanted=0):
        """Unlock each turn no piece runs on, but one for each of `wanted` pieces waiting for one,
        so the first waiter in rank takes it, and the one the suite keeps until it ends, for its
        reruns.  The handles it owns close (`give_back`): left open, a suite that grew and shed
        filled the table a stop check reads its run in.  With none waiting it leaves the line, but
        while a piece's place is in `take`: a machine may give back the last before that looks."""
        shed = False
        with self.lock:
            while len(self.idle) > wanted and len(self.slots) > 1:
                slot = self.idle.pop()
                self.slots.remove(slot)
                shed = True
                if self.give_back:
                    self.give_back([slot])
                else:
                    _unlock(slot)
            if not wanted and not self.waiting:
                self.queue.close()
                self.shown = False
        return shed

    def alone(self):
        """One turn kept once a suite's pieces end, and no other taken until a suite starts
        here (`suite`): what runs on it meanwhile runs alone."""
        self.cost = None
        self.shed()

    def release(self):
        try:
            self.queue.close()
            for slot in self.slots:
                _unlock(slot)
        finally:
            self.slots = []
            self.files.close()


def derived_heavy_limit(readings=None, running=None, job_cpus=HEAVY_CPUS,
                        job_mem_mb=HEAVY_MEM_MB, *, unit=False, others=(), check=False,
                        landing_since=None, seen=None, reserve=None, starting_mb=0, since=None):
    """Running suites plus how many more the live headroom fits; at least one.

    The runs slice's idle cores over one suite's 0.7, and free memory over 0.4 GB,
    whichever fits fewer.  Headroom already excludes running suites, so add
    them once; a saturated slice starts one only when none run. The runs'
    CPU room excludes host use outside the slice. Memory fits both the host
    above its reserve and the parent slice, with no growth under pressure. An
    unreadable gate fails open to the other resource, and to one suite where
    neither answers.  `job_cpus` and `job_mem_mb` are one job's cost, such as a suite
    piece's as measured (`suite_cost`). With `check`, a check's turns also fit each memory
    ceiling around it (`_memory_ceilings`), in the room left there now and in what is left of it
    once each turn held under it takes its cost, its use yet to rise: a sibling's turns under a
    ceiling of their own take none of it.  With `unit`, its pieces fit those and its own CPU
    ceiling, which only slows a check in one.
    Running and new never pass what the slice's cores and memory fit with nothing running:
    a held piece's use dips while it waits, and room read in a dip piled 60 turns on 8 cores.
    Of the `running` turns, those `others` hold take what their holders say a piece costs
    (`_held_cost`), and the rest -- the caller's own and those saying nothing -- the caller's:
    two lines whose pieces cost 2.0 and 0.7 counted each other's at their own and put 25.9
    cores' worth on 18 (11 Nov 2026).  With no `running` given, every held turn is another's.
    A `reserve` read already (`_reserve`) is not read again.
    What turns starting may yet use (`_held_cost`, for a sample begun at `since`) comes off the
    live room they share: the `others`' as said, the caller's own as `starting_mb`.
    """
    since, memory = time.time() if since is None else since, None
    if readings is None:
        readings = _run_readings(check=unit or check)
    if running is None:    # once sampled, as turns come and go meanwhile
        others = _heavy_held(since)
        if not (unit or check) and _starting_mb(others):    # its sample leaves out groups here
            around = host.host_readings(slice_dir=orch.slice_cgroup, check=True, memory_only=True)
            others = _heavy_held(since)
            memory = _shared_memory(readings, False, others, reserve)
            memory[-1].extend((inside, free, None) for inside, free, _ in _memory_ceilings(
                around, True, others)[1] if _starting_mb(inside))
        running = len(others)
    more = _more(readings, running, job_cpus, job_mem_mb, unit, others, check, memory=memory,
                 landing_since=landing_since, seen=seen, reserve=reserve, starting_mb=starting_mb)
    return 1 if more is None else max(1, running + more)


def places(piece_cpus, piece_mem_mb):
    """How many pieces of that cost this host fits now beside the turns held here, as a line's
    check reads its room: a red stack's narrowing runs as many probes here in a round where no
    suite helper has a place (land._round). 0 where none fits."""
    since = time.time()
    readings, others = _room_readings(), _heavy_held(since)
    return _more(readings, len(others), piece_cpus, piece_mem_mb, True, others) or 0


def _sure_config():
    """The settings in one read, without waiting on what is no regular file; `config.Error` where
    they cannot be known."""
    cfg = config._read_toml(path := config.HOME / config.CONFIG_NAME, config.read_regular)
    if cfg is None and os.path.lexists(path):    # a link to no file sets nothing knowable
        raise config.Error(f"cannot read {path}")
    return cfg or {}


def _sure_memory(readings, others, group):
    """`_shared_memory` with the room under the lower limit of the cgroup `group`, or None under
    memory pressure and where the pressure, the reserve or any limit or its use is unread."""
    try:
        if _memory_pressure_reason(readings)[0] or (
                readings.get("slice_memory_pressure", 0) is None
                and host.says_memory_pressure(orch.slice_cgroup())):
            return None
        reserve = config.min_free_mb(_total_mb(readings), fallback=None, cfg=_sure_config())
    except (config.Error, OSError):
        return None
    free, whole, shared, ceilings = _shared_memory(readings, True, others, reserve)
    if own := host._slice_memory(group, strict=True):    # no held turn is in there
        used, cap, _ = own
        ceilings = [*ceilings, ([], None if used is None else cap - used, None)]
    rooms = free, whole, *(left for _, left, _ in ceilings)
    sure = readings.get("memory_groups", ()) is not None and all(map(run_record.finite_number, rooms))
    return (free, whole, shared, ceilings) if sure else None


def idle_piece_fits(cpus, mem_mb, starting, group):
    """Whether CPU measured idle takes one more piece in the idle cgroup `group`, beside the
    `starting` ones no sample may show yet, where `places` finds none: a settled turn reserves
    cores it may not use, and what runs in `group` gives way once it does. Memory still counts
    every reservation. Anything unread, and any held turn not surely settled, answers no.
    `_piece_fits` with `strict` takes the last look."""
    room = host.runnable_cpu_room() if group is not None else None
    if room is None or _fits(room, cpus) <= starting:
        return False    # before the sample, which sleeps
    since = time.time()
    if (measured := idle_cpu.measure(orch.run_slice_cgroup(), group)) is None:
        return False
    try:
        readings = host.host_readings(slice_dir=orch.slice_cgroup, check=True, memory_only=True)
        with _place_costs():
            others = list(_held_prices(_heavy_max_existing() + 1, vouched=True, since=since,
                                       settled=True).values())
    except OSError:    # an extra look that fails leaves the ordinary wait
        return False
    if (not others or None in others or _starting_mb(others)
            or (memory := _sure_memory(readings, others, group)) is None):
        return False
    # No whole for the CPU: the sample holds every cap around `group`, less its live use.
    return _more_at(readings, len(others), True, others, min(room, measured[0]), None, memory, 0,
                    cpus, mem_mb) > starting


def fits_whole(command, cwd):
    """Whether the host has room now, beside the turns held here, for every piece of the suite
    `command` at once, as `derived_heavy_limit` reads it at a piece's measured cost under the
    check's own CPU and memory limits.  A suite in pieces takes each turn the host frees
    (`_GateHold.take`), so it has as many as fit with nothing using the host (`_at_rest`); one
    not cut into pieces is one.
    Where neither resource answers it has, as the derived limit fails open."""
    cpus, mem_mb = suite_cost(command, cwd, None)[1:]
    since = time.time()
    readings, others = _run_readings(check=True), _heavy_held(since)
    memory = _shared_memory(readings, True, others)
    room = _more(readings, len(others), cpus, mem_mb, True, others, memory=memory)
    every = _at_rest(readings, memory, cpus, mem_mb) if names_shard(command) else 1
    return room is None or room >= max(1, every)


def spare_capacity(cost):
    """What answers whether one more check of `cost`, (cpus, mem_mb) as `_more` prices one, fits
    beside every other held turn: asked inside `_place_costs` with their prices (`_held_prices`'
    values), it reads only what takes no wait, as the CPU sampled here, outside it, sleeps.

    Each price is charged against the CPU room of every group, this check's CPU limit and the
    memory above the reserve and under each ceiling; what is left must hold the check, `_more`
    must count one more, and a pin, which only caps it, must leave a turn.  An unknown price,
    room, pressure or ceiling, a setting it cannot read, turns switched off, a sample whose
    limits are not those read before it and at the end (`host.ceiling_files`), or one older than
    a gate's poll from its start answers no.
    """
    ceilings = functools.partial(host.ceiling_files, orch.slice_cgroup, orch.run_slice_cgroup)
    at, before = time.monotonic(), ceilings()    # a change from here on shows at the end
    sampled, finite = _run_readings(check=True, all_limits=True), run_record.finite_number

    def bounds(readings):    # what bounds a CPU reading, each ceiling with the group setting it
        return [*map(readings.get, ("cpus", "check_cpu_limit", "slice_cpu_quota", "cpu_ceilings"))]

    def fits(others):
        if (None in others or os.environ.get("AK_MAX_RUNS") == "0" or before is None
                or before and bounds(before["cpu"]) != bounds(sampled)):
            return False
        now = {**sampled, **_run_readings(check=True, all_limits=True, memory_only=True)}
        pressure = now.get("slice_memory_pressure")
        sourced = before.get("pressure", "slice_memory_pressure" in now)    # a file, or a value
        try:
            cfg = _sure_config()
            pinned, reserve = config.max_gates(cfg), config.min_free_mb(
                _total_mb(now), fallback=None, cfg=cfg)
            memory = _shared_memory(now, True, others, reserve)
            groups = now.get("cpu_groups", [(_effective_cpu(now),
                                             host._reading(now, "slice_cpu_used"))])
            rooms = [(ceiling - used if finite(ceiling) and finite(used) and used >= 0 else None, 0)
                     for ceiling, used in groups]
            if "check_cpu_limit" in now:
                rooms.append((now["check_cpu_limit"], 0))
            rooms += [(free, 1) for free in (memory[0], *(free for _, free, _ in memory[3]))]
            more = _more(now, len(others), *cost, False, others, memory=memory)
            caps = Counter((group, cap) for group, _, cap in now.get("memory_groups") or ())
        except (config.Error, TypeError, ValueError, OverflowError):    # unreadable or partial
            return False
        return (bool(groups) and (pinned is None or len(others) < pinned)
                and (finite(pressure) and pressure >= 0 or pressure is None and not sourced)
                and Counter(before.get("memory", ())) <= caps    # each cap the refresh read
                and all(finite(room) and _fits(room - sum(price[part] for price in others),
                                               cost[part]) > 0 for room, part in rooms)
                and (more or 0) > 0
                and ceilings() == before and time.monotonic() - at <= GATE_POLL)

    return fits


def _at_rest(readings, memory, cpus, mem_mb, *, rejoining=False):
    """Pieces fitting the host, slice and check limits at rest. Use remaining room where
    only that is known for a hard memory limit. Count zero without a measurement."""
    free_mb, whole_mb, shared, ceilings = memory
    # Rejoining estimates the host from free memory only without a total or shared limit.
    if rejoining and whole_mb is None and not shared:
        whole_mb = free_mb
    wholes = [(host._reading(readings, "cpus", "nproc"), cpus),
              (host._reading(readings, "slice_cpu_quota"), cpus),
              (_check_cpu_limit(readings), cpus),
              (whole_mb, mem_mb),
              *((ceiling if run_record.finite_number(ceiling) else free, mem_mb)
                for _, free, ceiling in ceilings)]
    return max(0, min((_fits(whole, cost) for whole, cost in wholes if run_record.finite_number(whole)),
                      default=0))


def _unit_group(name, caller):
    """The widest matching ancestor covers every possible sharer of an ambiguous unit."""
    root = host.cgroup_path()
    if name == "/":
        return root
    if not caller or not name or "\0" in name or {".", ".."}.intersection(name.split("/")):
        return None
    if name.startswith("/"):
        for path in (Path(name), host.cgroup_path(name)):
            if path.is_relative_to(root) and caller.is_relative_to(path):
                return path
        return None
    parts = caller.relative_to(root).parts
    suffix = Path(name).parts
    for end in range(len(suffix), len(parts) + 1):
        if parts[end - len(suffix):end] == suffix:
            return root.joinpath(*parts[:end])


def _memory_ceilings(readings, check, others):
    """Whether a shared slice or unit bounds the host estimate, and each limit as
    (other turns sharing it, free, ceiling). An unnamed holder may share any group."""
    def inside(group):
        return [cost for cost in others if not cost or len(cost) < 3 or not cost[2]
                or (group and Path(cost[2]).is_relative_to(group))]

    if named := readings.get("memory_groups"):
        return False, [(inside(group), free, cap) for group, free, cap in named]
    if not check:
        if pool := host._slice_or_unit_memory(readings):
            used, high, *_ = pool
            of_slice = all(host._usable_mb(host._reading(readings, f"slice_memory_{part}_mb"))
                           for part in ("used", "high"))
            # It holds every turn at rest, but one starting takes live room of its own groups:
            # a slice's here, a unit's as `derived_heavy_limit` reads those around this process.
            live = inside(orch.slice_cgroup()) if of_slice else []
            return True, [(others, None, high), (live, high - used, None)]
        return False, []

    usable = host._usable_mb

    def limit(group, used, high):
        free = high - used if usable(used) else None
        return inside(group) if group else others, free, high

    high = readings.get("slice_memory_high_mb")
    unit = host._unit_memory(readings, require_used=False)
    cap = host._reading(readings, "unit_memory_max_mb")
    free = host._reading(readings, "unit_memory_max_headroom_mb")
    measured = run_record.finite_number(free)
    relative = host.process_cgroup() if usable(high) or unit or usable(cap) or measured else None
    caller = (host.cgroup_path(relative) if relative and
              not {".", ".."}.intersection(relative.split("/")) else None)
    ceilings = []
    if usable(high):
        group = orch.slice_cgroup() if caller else None
        if not group or caller.is_relative_to(group):
            ceilings.append(limit(group, readings.get("slice_memory_used_mb"), high))
    if unit:
        used, high, _, name, _ = unit
        ceilings.append(limit(_unit_group(name, caller), used, high))
    shared = bool(ceilings)
    if measured:
        # A measured aggregate charges named holders only in the caller's known subtree.
        ceilings.append((inside(caller), free, cap))
    elif usable(cap):
        ceilings.append((others, None, cap))
    return shared, ceilings


def _check_cpu_limit(readings):
    limit = host._reading(readings, "check_cpu_limit")
    return limit if limit is not None and math.isfinite(limit) and limit > 0 else None


def _room_readings(owned=()):
    """The run readings a check reads its room in: at the top CPU weight (the line's checker) the
    use lower-weighted runs hold is its own (`host.kept_cpu`)."""
    return _run_readings(check=True, priority=True, cpu_peers=lambda: _cpu_peers(owned))


def _reserve(total):
    """The memory a host of `total` MiB keeps free: without a total, only an explicit minimum;
    none where the setting is invalid."""
    try:
        return config.min_free_mb(total, fallback=0)
    except config.Error:
        return 0


def _shared_memory(readings, check, others, reserve=None):
    """Room for new turns now and for all reservations at rest. The reserve, read here unless
    given, belongs to the host alone."""
    free, total = _free_mb(readings), _total_mb(readings)
    if reserve is None:
        reserve = _reserve(total)
    room = free - reserve if run_record.finite_number(free) else None
    whole = total - reserve if total else None
    return room, whole, *_memory_ceilings(readings, check, others)


def _memory_candidates(memory, cost, others=(), starting_mb=0):
    """How many pieces fit now under each measured limit, before counting reservations, beside
    what is starting there: of the `others` those that share it, and the caller's `starting_mb`."""
    free, _, _, ceilings = memory
    rooms = [(free, others), *((room, inside) for inside, room, _ in ceilings)]
    return [_fits(room - starting_mb - _starting_mb(sharing), cost)
            for room, sharing in rooms if run_record.finite_number(room)]


def _piece_fits(cpus, mem_mb, landing_since, waited=False, group=None, strict=False):
    """An idle turn is already reserved. Only live room can have gone away: memory, the line's
    share of the CPU beside a waiting run, and a free core, unless it has `waited` for one. A piece
    that runs in a cgroup `group`, not its caller's own, needs room under that one's cap too, and
    before approval (`landing_since` None, not `waited`) a host-wide spare core: its idle group
    cannot reclaim its controller's yielding peers. `strict`, for one only `idle_piece_fits` let
    in, refuses what it cannot read (`_sure_memory`)."""
    if landing_since is None:
        room, shared = (None if waited else
                        host.runnable_cpu_room() if group is not None else host.cpu_room()), None
    else:
        room, usage = host.cpu_room_with_usage(orch.slice_cgroup, orch.run_slice_cgroup,
                                               room=not waited)
        shared = _shared_cpu_free(usage, _effective_cpu(usage), landing_since)
    if any(free is not None and _fits(free, cpus) < 1 for free in (room, shared)):
        return False
    readings = host.host_readings(slice_dir=orch.slice_cgroup, check=True, memory_only=True)
    if strict:
        memory = _sure_memory(readings, (), group) if room is not None else None
        return memory is not None and all(places > 0 for places in _memory_candidates(memory, mem_mb))
    if _memory_pressure_reason(readings)[0]:
        return False
    used, cap, _ = host._slice_memory(group) or (None, None, None)
    if used is not None and _fits(cap - used, mem_mb) < 1:
        return False
    memory = _shared_memory(readings, True, ())
    return all(places > 0 for places in _memory_candidates(memory, mem_mb))


def _first_waiting_queued_at(now):
    """`queued_at` of the fresh `first_in_line` run when `.slots.queue` and its regular
    `run.json` consistently mark a waiting top-level run; None otherwise."""
    def stamp(path, parent=False):
        try:
            pst = os.lstat(path.parent) if parent else None
            st = os.lstat(path) if pst is None or stat.S_ISDIR(pst.st_mode) else None
            return (((pst.st_dev, pst.st_ino) if pst else None, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
                    if st is not None and stat.S_ISREG(st.st_mode) else None)
        except OSError:
            return None
    def read_dict(path, parent=False):
        try:
            before = stamp(path, parent)
            raw = None if before is None else config.read_regular(path)
            data = json.loads(raw.decode(), parse_constant=int, object_pairs_hook=waiter._strict) if raw is not None and stamp(path, parent) == before else None
            return (before, raw, data) if isinstance(data, dict) else None
        except (OSError, ValueError, TypeError, RecursionError, OverflowError):
            return None
    if (qsnap := read_dict(qpath := config.RUNS / ".slots.queue")) is None:
        return None
    try:
        name_max = max(0, os.pathconf(config.RUNS, "PC_NAME_MAX")) or 255
    except (OSError, ValueError, AttributeError):
        name_max = 255
    def safe(s):
        try:
            return (isinstance(s, str) and bool(s) and not s.startswith(".") and not any(c in s for c in "/\\\0")
                    and len(s.encode()) <= name_max and len(os.fsencode(s)) <= name_max
                    and stat.S_ISDIR(os.lstat(config.RUNS / s).st_mode))
        except FileNotFoundError:
            return True
        except (OSError, UnicodeEncodeError, ValueError):
            return False
    at, since, queue, running = (qsnap[2].get(k) for k in ("at", "since", "queue", "running"))
    if (not (run_record.finite_number(at) and run_record.finite_number(since) and 0 < since <= at <= now
             and type(running) is int and running >= 0 and isinstance(queue, list) and queue
             and all(safe(item) for item in queue) and len(set(queue)) == len(queue))
            or now - at >= (stale := waiter.stale_after(len(queue) - 1, SLOT_POLL) + 3 * SLOT_POLL)):
        return None
    if (rsnap := read_dict(rpath := config.RUNS / queue[0] / "run.json", True)) is None:
        return None
    depth, queued_at, has_pid, pid, ident = (state := rsnap[2]).get("run_depth", 0), state.get("queued_at"), "pid" in state, state.get("pid"), state.get("process_identity")
    if (state.get("run_id") != queue[0] or (depth is not None and (type(depth) is not int or depth != 0))
            or state.get("state") != "queued" or state.get("slot_waiting") is not True
            or not (run_record.finite_number(queued_at) and 0 < queued_at <= at)
            or (not has_pid and ident is not None)
            or (has_pid and (type(pid) is not int or not 0 < pid < 2**31))
            or (ident is not None and not (isinstance(ident, dict) and isinstance(ident.get("boot"), str)
                and ident["boot"] and type(ident.get("ticks")) is int and ident["ticks"] >= 0))):
        return None
    # Re-confirm `.slots.queue` and the head receipt, then live owner, stamps and freshness.
    return (float(queued_at) if read_dict(qpath) == qsnap and read_dict(rpath, True) == rsnap
            and (ident is None or (isinstance(cur := host.process_identity(pid), dict)
                 and cur.get("boot") == ident["boot"] and cur.get("ticks") == ident["ticks"]))
            and stamp(qpath) == qsnap[0] and stamp(rpath, True) == rsnap[0]
            and run_record.finite_number(now2 := time.time()) and at <= now2 and now2 - at < stale else None)


def _effective_cpu(readings):
    """The runs' CPU ceiling after use outside the slice."""
    cpus = host._reading(readings, "cpus", "nproc")
    cpu_quota = host._reading(readings, "slice_cpu_quota")
    if cpu_quota is None:
        if host._reading(readings, "slice_cpu_used") is None:
            return None
        cpu_quota = cpus
    outside = host._reading(readings, "outside_cpu_used")
    return min(cpu_quota, cpus - outside) if outside is not None and cpus is not None else cpu_quota


def _shared_cpu_free(readings, effective, landing_since):
    """Additional measured CPU headroom for high-priority landing-line checks while lower-weight
    runs stall with a fresh waiter in first place, or without one when checks use CPU, builds wait
    longer than they run, and total demand exceeds 90% of effective CPU. None keeps existing
    admission."""
    nonneg = ("kept_cpu", "slice_cpu_used", "building_cpu_used", "seats_cpu_used", "outside_cpu_used")
    v = {k: readings.get(k) for k in (*nonneg, "building_cpu_waited", "slice_cpu_quota")}
    cpus = host._reading(readings, "cpus", "nproc")
    pos = (landing_since, effective, cpus, v["building_cpu_waited"],
           *((v["slice_cpu_quota"],) if v["slice_cpu_quota"] is not None else ()))
    if (not (all(run_record.finite_number(x) and x > 0 for x in pos)
             and all(run_record.finite_number(v[k]) and v[k] >= 0 for k in nonneg))
            or landing_since > (now := time.time())):
        return None
    other = v["building_cpu_used"] + v["building_cpu_waited"] + v["seats_cpu_used"]
    cap = 0.90 * effective
    def above(a, b, scale=0.0):
        return a > b and not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12 * scale)
    if (queued_at := _first_waiting_queued_at(now)) is not None:
        check_age, run_age = now - landing_since, now - queued_at
        share = check_age / (check_age + run_age) if check_age + run_age > 0 else 0.5
        check_base = min(0.70, max(0.20, 0.90 * share)) * effective
    elif (above(v["kept_cpu"], 0.0, v["building_cpu_used"])
          and above(v["building_cpu_waited"], v["building_cpu_used"])
          and above(v["kept_cpu"] + other, cap, cpus)):
        check_base = 0.70 * effective
    else:
        return None
    # Lend any unused part of the lower-weight share and subtract actual check use once.
    return check_base + max(0.0, cap - check_base - other) - v["kept_cpu"]


def _more(readings, running, job_cpus, job_mem_mb, unit, others, check=False, *, memory=None,
          landing_since=None, seen=None, reserve=None, starting_mb=0):
    """How many more jobs fit beside `running`, as `derived_heavy_limit` weighs them; None where
    neither resource answers. Save only measured room for repricing in `seen`."""
    if readings.get("cpu_moved") or _memory_pressure_reason(readings)[0]:
        return 0
    if (cpu_quota := _effective_cpu(readings)) is not None:
        used = host._reading(readings, "slice_cpu_used")
        cpu_free = cpu_quota - used if used is not None else float(cpu_quota)
        if landing_since is not None and (shared := _shared_cpu_free(readings, cpu_quota, landing_since)) is not None:
            cpu_free = min(cpu_free, shared)
        cpu_whole = cpu_quota
    else:
        cpus = host._reading(readings, "cpus", "nproc")
        load = host._reading(readings, "load", "load1", "load_1m")
        if cpus is not None and load is not None:
            cpu_free = cpus - load
        elif cpus is not None:
            cpu_free = float(cpus)
        else:
            cpu_free = None
        cpu_whole = cpus
    memory = memory or _shared_memory(readings, unit or check, others, reserve)
    more = functools.partial(_more_at, readings, running, unit, others, cpu_free, cpu_whole, memory,
                             starting_mb)
    result = more(job_cpus, job_mem_mb)
    if seen is not None and result is not None:
        seen[:] = readings, memory, running, more
    return result


def _more_at(readings, running, unit, others, cpu_free, cpu_whole, memory, starting_mb,
             job_cpus, job_mem_mb):
    _, mem_whole, _, ceilings = memory
    candidates = _memory_candidates(memory, job_mem_mb, others, starting_mb)
    if cpu_free is not None:
        candidates.append(_fits(cpu_free, job_cpus))
    mine = max(0, running - len(others))
    if unit and (own_cpu := _check_cpu_limit(readings)) is not None:
        candidates.append(_fits(own_cpu, job_cpus) - mine)
    if limits := readings.get("inherited_cpu"):
        # Only CPU use in the holder's own group can offset its reservation.
        own = limits[0][0]
        held = Counter({own: mine * job_cpus})
        for cost in others:
            path = os.path.realpath(cost[2]) if cost and len(cost) > 2 and cost[2] else own
            held[path] += cost[0] if cost else job_cpus
        pending = held - Counter(readings["holder_usage"])
        for group, cap, used in limits:
            if cap is not None:
                inside = [p for p in held if not group or Path(p).is_relative_to(group)]
                charge = max(sum(held[p] for p in inside), (used or 0) + sum(pending[p] for p in inside))
                candidates.append(_fits(cap - charge, job_cpus))
        if shared := readings.get("cpu_sets"):
            # Groups with no limit in common still meet on the processors both may use.
            sets, idle = shared
            if not held.keys() <= sets.keys():    # one took turns since: the next look samples it too
                return 0
            for amounts, room in ((held, dict.fromkeys(idle, 1.0)), (pending, idle)):
                candidates.append(_fits(_spare_cpus(sets, own, amounts, room), job_cpus))
    for inside, _, ceiling in ceilings:
        if run_record.finite_number(ceiling):
            candidates.append(_fits(ceiling - sum(cost[1] for cost in inside if cost), job_mem_mb)
                              - mine - sum(not cost for cost in inside))
    if not candidates:
        return None
    said = [cost for cost in others if cost]
    candidates += [_fits(total - sum(cost[part] for cost in said), job) - (running - len(said))
                   for part, (total, job) in enumerate(((cpu_whole, job_cpus),
                                                        (mem_whole, job_mem_mb)))
                   if total is not None]
    return max(0, min(candidates))


def _spare_cpus(sets, own, amounts, room):
    """How many more cores group `own` can use on its processors once every group in `sets`, {group:
    its processors}, has its share of `amounts` on its own, each processor holding its `room`.  A
    group whose processors are unknown, an empty set, takes none.

    Three sets can fill a processor that any two of them leave free, so the amounts are placed, the
    caller's last: each goes by the shortest path to room, moving what is in its way to another
    processor of its own set.
    """
    mine, wanted, dust = sets[own], Counter(), 1e-12
    for group, cpus in sets.items():
        wanted[cpus] += amounts[group]
    kept = wanted.pop(mine)
    # Off the caller's processors first: what lands on them only has to be moved off again.
    order = {cpus: sorted(cpus, key=mine.__contains__) for cpus in (*wanted, mine)}
    left, placed = dict(room), {cpu: Counter() for cpu in room}

    def path(start):
        """From a processor with room back to the set `start`: processor, set, processor, ..."""
        came, queue = {start: None}, [start]
        for cpus in queue:    # grows by each set found in the way
            for cpu in order[cpus]:
                if cpu in came:
                    continue
                came[cpu] = cpus
                if left[cpu] > dust:
                    found = [cpu]
                    while (back := came[found[-1]]) is not None:
                        found.append(back)
                    return found
                movable = [other for other, cores in placed[cpu].items()
                           if cores > dust and other not in came]
                came.update(dict.fromkeys(movable, cpu))
                queue += movable
        return None

    for cpus, amount in (*wanted.items(), (mine, math.inf)):
        got = 0.0
        while amount - got > dust and (found := path(cpus)):
            onto, off = zip(found[::2], found[1::2]), [*zip(found[2::2], found[1::2])]
            step = min(amount - got, left[found[0]], *(placed[cpu][who] for cpu, who in off))
            got += step
            left[found[0]] -= step
            for cpu, who in onto:
                placed[cpu][who] += step
            for cpu, who in off:
                placed[cpu][who] -= step
    return got - kept


def _fits(room, cost):
    """How many of `cost` fit in `room`.  Costs taken from a whole leave float dust, and dust
    must not cost a place: 4 cores less two at 0.8 over 0.8 is 2.9999999999999996."""
    return int(round(room / cost, 9))


def whole_checks_that_fit(command=None):
    """How many checks running `command` fit side by side, as `gate_turn` hands out turns.

    A sharded suite takes every free turn, so one fits; any other takes one turn of the
    pinned count, or of the derived one when nothing pins it or the pin means no cap.
    """
    if names_shard(command or ""):
        return 1
    try:
        pinned = config.max_gates()
    except config.Error:
        pinned = None
    return pinned or derived_heavy_limit()


def _acquire_gate_turn(run_dir, log_path, log, command=None, cwd=None, *, context=None,
                       elsewhere=None, until=None, wait=True, seen=None, spare=None, keep_log=False):
    """Hold host-wide heavy-suite turns.

    While it waits it asks `elsewhere()` each poll, before it looks for a turn here; once that
    answers, it stops waiting and holds none, as it does once `until(seconds)` answers: that
    waits out each poll in place of a sleep, and is asked again once this ranks first for a turn.
    Without `wait` it holds only a turn free at its first look, and none where it would wait.
    `seen`, a list, gets what that look weighed (`_more`).
    `spare`, (cost, fits), asks for one turn at `cost` behind every waiter, free only where
    `fits(others)` says so of the held prices, and none while another admission is under way
    (`spare_turn`).
    """
    record = context if context is not None else (run_record.read_state(run_dir) or {}
                                                if run_dir else {})
    repo = record.get("repo")
    is_landing = bool(record.get("landing"))
    # the line's checker marks no member's record: a check with only a context is the line's own
    line = is_landing and not run_dir and record.get("line", "unnamed")
    landing_since = _first_landing_wait(run_dir) if run_dir else record.get("since")
    if line and not (run_record.finite_number(landing_since) and landing_since > 0):
        landing_since = None
    self_id = run_dir.name if run_dir else record.get("run_id")
    if not repo or os.environ.get("AK_MAX_RUNS") == "0":
        return None
    pieces = names_shard(command or "")
    cost = spare[0] if spare else suite_cost(command, cwd or repo, run_dir)[1:] if pieces else (
        HEAVY_CPUS, HEAVY_MEM_MB)
    said_bad = []
    config.RUNS.mkdir(parents=True, exist_ok=True)
    files = ExitStack()
    # A landing suite is seen waiting from its first look at the turns until it holds them.
    waiting = ExitStack()
    try:
        # A lander's wait counts from the start of its first landing wait, not from the lap.
        me_since = (math.inf if spare else
                    landing_since if is_landing and landing_since is not None else time.time())
        if is_landing and run_dir and landing_since is None:
            # Its first landing wait starts here, as its file says: a waiter on older code
            # ranks it by this marker, and must rank it by the same start.
            _seed_landing_wait(run_dir, me_since)
        # What it ranks by (`_gate_waiter_before`): its own, or a round check's of no run.
        rank = own = self_id, me_since, is_landing, line
        hold = None

        def stand():
            """Whether what a line's check ranks by changed: it is its own only while its line
            waits for it (`_still_landing`), as a change can join a line everybody had left."""
            nonlocal rank
            if not line or (rank is own) == _still_landing(context):
                return False
            rank = (None, time.time(), False, False) if rank is own else own
            if hold is not None:
                hold.landing_since = landing_since if rank[3] else None
            return True

        def filed(holds):
            run_id, since, landing, its_line = rank
            return landing_wait(landing, since, run_id, its_line, holds)
        stand()
        request = waiting.enter_context(ExitStack())
        request.enter_context(filed(False))
        # Only turns granted stay open between looks, one handle each: probes left open filled
        # the table the next look read the minimum in.
        seen_slots, owned, granted = 0, {}, {}
        slot_lock = nullcontext()

        def close_owned():
            with ExitStack() as handles:    # each closes, whichever raises
                for fh in owned.values():
                    handles.enter_context(fh)
        files.callback(close_owned)

        def give_back(turns):
            """Close turns lost on rank or shed so the next look can read the reserve.  One no
            piece started on leaves its file the time it had before its grant."""
            for fh in turns:
                before, grant = granted.pop(fh, (None, None))
                if before is not None and _stamp(fh) == grant:
                    with suppress(OSError):
                        os.utime(fh.fileno(), ns=(before, before))
                del owned[fh.name]    # another holder can set its price as soon as we unlock
                try:
                    _unlock(fh)
                finally:
                    with suppress(OSError):    # a price left unwritten (`_say_cost`) fails no wait
                        fh.close()
            return []

        def admit(mine=(), idle=(), cost=cost, seen=None):
            """`idle` of `mine` run no piece: they are of those the headroom fits, not running."""
            nonlocal seen_slots
            try:
                pinned = None if pieces or spare else config.max_gates()
            except config.Error as exc:
                if log is not None and not said_bad:
                    said_bad.append(True)
                    log(f"done-when: {exc} · the heavy suite takes a derived turn")
                pinned = None
            # CPU sampling sleeps; locking free slots across it would count them as running.
            since = time.time()
            readings = _room_readings(owned) if pinned is None and not spare else None
            # A shed must finish unlocking before growth can reuse or close the same handle.
            # Keep membership for _say_cost before turns fill the table. A spare rechecks it live.
            with slot_lock, _place_costs(wait=not spare), \
                    (nullcontext() if spare else host.pinned_cgroup()):
                total = max(1, _heavy_max_existing() + 1, seen_slots)
                # Read before the turn files open: they can fill the descriptor table, and a
                # minimum left unread for want of a descriptor spent the whole reserve.
                reserve = (None if readings is None or _memory_pressure_reason(readings)[0]
                           else _reserve(_total_mb(readings)))
                # holders say theirs only under this lock
                prices = _held_prices(total, vouched=bool(spare), since=since, owned=owned)
                opened = []

                def open_slot(index):
                    path = gate_lock(repo, index)
                    if (fh := owned.get(str(path))) is None:
                        opened.append(fh := path.open("a"))
                    return fh

                # Older suites do not take _place_costs, so keep probes locked through admission.
                probes = set()
                def probe(fh):
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return False
                    probes.add(fh)
                    return True

                try:
                    slots = [open_slot(index) for index in range(total)]
                    others = []
                    for index, fh in enumerate(slots):
                        if fh not in mine and not probe(fh):
                            others.append(prices.get(index))
                    held = len(slots) - len(probes)
                    if spare:
                        new_limit = held + spare[1](others)
                    else:
                        new_limit = pinned if pinned is not None else derived_heavy_limit(
                            readings, held - len(idle), *cost, unit=pieces, others=others,
                            check=True, seen=seen, reserve=reserve,
                            landing_since=landing_since if rank[3] else None,
                            starting_mb=sum(cost[1] for fh in mine if fh not in idle
                                            and _measured(cost) and _unseen(_stamp(fh), since)))
                    while len(slots) < new_limit:
                        slots.append(open_slot(len(slots)))
                    seen_slots = len(slots)
                    candidates = []
                    if held < new_limit:
                        wanted = new_limit - held if pieces else 1
                        for fh in slots[:new_limit]:
                            if fh not in mine and probe(fh):
                                candidates.append(fh)
                            if len(candidates) == wanted:
                                break
                    # Kept, every file opened here leaves the table as full as now, and the next
                    # look needs one more to read the minimum: a full one gives back a turn beyond
                    # the first a check holds.
                    new = [fh for fh in candidates if fh in opened]
                    if new and len(new) == len(opened) and (mine or new[-1] is not candidates[0]):
                        try:
                            os.close(os.dup(new[-1].fileno()))
                        except OSError as exc:
                            if exc.errno == errno.EMFILE:
                                candidates.remove(new[-1])
                    for fh in candidates:    # taken from now, and again as a piece claims it
                        before = _stamp(fh)
                        said = _say_cost(fh, cost, start=True)
                        granted[fh] = before, _stamp(fh)
                        if spare and not said:    # others would count it at a price not its own
                            return [], new_limit, held
                        owned[fh.name] = fh
                    probes.difference_update(candidates)
                    return candidates, new_limit, held
                finally:
                    for fh in probes:
                        fcntl.flock(fh, fcntl.LOCK_UN)
                    for fh in opened:
                        if owned.get(fh.name) is not fh:
                            fh.close()
        slot, limit, held = admit(seen=seen)
        if not limit:
            files.close()
            return None
        if not slot or _gate_waiter_before(repo, *rank, False):
            if not wait:
                files.close()
                return None
            slot = give_back(slot)
            began = time.monotonic()
            counted = (time.time(), began)
            if until is None:    # a split already reports its wait from the first poll
                waiting.enter_context(check_activity.waiting())
            said = f"waiting for a heavy suite turn · {held} running · {max(0, limit - held)} more fit"
            if log is not None:
                log(f"done-when: {said}")
            marked = mark_gate_wait(run_dir, repo) if run_dir else None
            if not is_landing:
                rank = self_id, marked or time.time(), False, False
            step = history.close_step(run_dir.name) if run_dir else None
            turnless = False
            try:
                while True:
                    if keep_log:    # earlier pieces' output and timing offsets still count
                        log_path.touch()
                    else:
                        log_path.write_text(said + "\n")
                    run_record.stop_check(run_dir)
                    if (until or time.sleep)(GATE_POLL):
                        turnless = True
                        break
                    if stand():
                        request.close()
                        request.enter_context(filed(False))
                        counted = (time.time(), time.monotonic())
                    # a checker's wait is its member's, kept beside that member's line time
                    if run_dir or rank[2]:
                        counted = count_wait(self_id, "suite" if run_dir else "lander", counted)
                    # Rank decides this host's turns, never who asks the helper (owner, 30 Oct
                    # 2026: nothing waits for compute), as the first may not ask for long: it
                    # waits here to rerun what a machine failed, or sets up a new machine, and a
                    # suite on one takes nothing from a wait here.
                    if elsewhere and elsewhere():
                        turnless = True
                        break
                    slot, limit, held = admit()
                    if not limit:
                        turnless = True
                        break
                    said = f"waiting for a heavy suite turn · {held} running · {max(0, limit - held)} more fit"
                    if slot and not _gate_waiter_before(repo, *rank, False):
                        turnless = bool(until and until(0))
                        break
                    slot = give_back(slot)
            finally:
                if run_dir:
                    mark_gate_wait(run_dir, None)
                if run_dir or rank[2]:
                    count_wait(self_id, "suite" if run_dir else "lander", counted)
            if run_dir:
                history.open_step(run_dir.name, step)
            if turnless:
                files.close()
                return None
            if log is not None:
                log(f"done-when: took a heavy suite turn after "
                    f"{orch.span(time.monotonic() - began)}")
        elif until and until(0):    # its last waiting piece may have started there meanwhile
            files.close()
            return None
    except BaseException:
        files.close()
        raise
    finally:
        waiting.close()
    if not pieces:
        return _GateHold(files, slot, context, stamp=True)

    def refresh():
        if not stand():
            return
        if hold is not None:
            with hold.lock:     # its next look queues it as what it is now
                hold.queue.close()
                hold.shown = False
                waiting.close()

    def beyond(freed):
        """Of `freed`, turns past this check's first, those it ranks first for as it holds one."""
        if freed:
            refresh()
            if _gate_waiter_before(repo, *rank, True):
                return give_back(freed)
        return freed

    def more(mine, idle, cost):
        refresh()
        freed, limit, _ = admit(mine, hold.idle[:idle], cost)
        return beyond(freed), limit

    @contextmanager
    def queued():
        stand()
        counted, (_, since, landing, _) = (time.time(), time.monotonic()), rank
        with waiting:
            waiting.enter_context(filed(True))
            if run_dir:
                mark_gate_wait(run_dir, repo, since)
            try:
                yield
            finally:
                if run_dir:
                    mark_gate_wait(run_dir, None)
                if run_dir or landing:
                    count_wait(self_id, "suite" if run_dir else "lander", counted)
    extra = beyond(slot[1:])
    hold = _GateHold(files, slot[:1] + extra, context, limit, more, queued, cost,
                     landing_since=landing_since if rank[3] else None, stamp=True,
                     give_back=give_back)
    slot_lock = hold.lock
    return hold


@contextmanager
def spare_turn(repo, log_path, command=None):
    """`suite_env()` with `repo`'s own pytest options while this thread holds one heavy-suite turn
    on this host for a check of that checkout that nothing waits for, or None where none is surely
    free now.

    One turn, priced as `command` was measured, even for a suite in pieces.  It is admitted as
    any other (`_acquire_gate_turn`) but never waits, asks no helper, takes none inside a turn
    and yields to every waiter.  A pinned count only caps it: what is held, each at a price its
    holder vouches for, must leave it room (`spare_capacity`).  What cannot be read means None;
    a stop of the run this is part of is raised.
    """
    try:
        project = config.repo_env(repo)
        hold = _spare_hold(repo, log_path, command)
    except (config.Error, OSError, UnicodeError):
        hold = None
    if hold is None:
        yield None
        return
    _GATE_HELD.hold = hold
    try:
        env = suite_env()
        # One poll checks many projects, and may have started below the run of any of them.
        gitcall.set_addopts(env, project)
        yield env
    finally:
        release_turn()


def _in_gate():
    # Between sharded commands the list still owns its records and trees, but no turn.
    return any(getattr(_GATE_HELD, name, None) is not None
               for name in ("hold", "away", "here", "first"))


def _spare_hold(repo, log_path, command):
    """`spare_turn`'s hold, or None.  All that runs Git, samples the CPU or reads every run comes
    before the lock ordinary checks wait for."""
    if (_in_gate() or os.environ.get("AK_HEAVY_TURN") or not gitcall.registered_checkout(repo)
            or _gate_waiter_before(repo, None, math.inf, holds=False)):
        return None
    cost = suite_cost(command, repo, None)[1:] if command else (HEAVY_CPUS, HEAVY_MEM_MB)
    marker = Path(gitcall.run_child_env().get(worker.RUN_MARKER) or os.devnull)
    run_dir = next((path for path in (marker, *marker.parents)
                    if (path / "run.json").exists()), None)
    room = spare_capacity(cost)
    if not gitcall.registered_checkout(repo):    # it may have gone while the CPU was sampled
        return None

    def fits(others):
        free = "tests" in machines.work(machines.HERE) and room(others)
        if run_dir:    # a stop being written now is not waited for: the lock's error means None
            with run_record.recovery_lock(run_dir, wait=False):
                run_record.stop_check(run_dir)
        return free

    return _acquire_gate_turn(None, log_path, None, context={"repo": str(repo)}, wait=False,
                              spare=(cost, fits))


def _finish_suite(away, parcels):
    shards = parcels.pop((away.alias, away.key), {})
    costs = helper.finish(away, limits={shard: mb for shard, (_, mb) in shards.items()})
    if costs and shards:
        history.helper_costs((ended, costs[shard]) for shard, (ended, _) in shards.items()
                             if ended and ran_to_end(ended.get("exit")) and shard in costs)


def _finish_one(away, completed):
    """Finish a single-piece tree and keep its 1/1 measurements on its one completed check."""
    costs = helper.finish(away)
    if completed and completed.get("split_id") and costs and "1/1" in costs:
        history.helper_costs([(completed, costs["1/1"])])


def _first_turn(command):
    """Keep this command's first look for its split, even if it starts on a helper."""
    _GATE_HELD.seen = []
    if _home_tests():
        return _GATE_HELD.home(command, wait=False, seen=_GATE_HELD.seen, keep_log=True)


@contextmanager
def list_turn(run_dir, log_path, log, cmds, cwd, *, heavy=True, shard=None, context=None):
    """Reserve a leading suite before a spare check can take its turn. A later one may never run."""
    suite = next(filter(names_shard, cmds), None) if shard is None else None
    with (gate_turn(run_dir, log_path, log, suite, cwd, context=context,
                    defer=suite is not None and suite != cmds[0])
          if heavy or suite else nullcontext()):
        yield suite


@contextmanager
def gate_turn(run_dir, log_path, log, command=None, cwd=None, *, context=None, commit=None,
              defer=False):
    """One host-wide heavy-suite turn for a list, or a placement per sharded command.

    Only the heavy suite -- the `# once` line, the repository's `tests:` suite --
    takes one at landing; every other done-when command
    runs without.  A
    suite builds its own Postgres, port and temp dir at ~0.7 core and ~0.4 GB, so
    a suite starts when the slice's live headroom fits one more, or none run,
    counting running suites once; an explicit
    `max_gates` pins the count instead.  A turn is a flock on one of the host's
    slot files, which the kernel lets go of when its holder dies, so a killed
    suite never blocks the next.  With no `run_dir`, a read-only `context` lets a checker
    take a turn without marking or changing any member's record; the member's history
    row keeps how long the checker waited.
    A waiting suite rewrites its own log every poll,
    so the stall ladder reads the wait as life, and says so on its record for `ak
    run status`; the ceiling starts once the turn is its own, and a stop lands
    while it waits as it does mid-list.  A run without a repository, a direct
    caller with no record or context and the test suites' `AK_MAX_RUNS=0` take no turn;
    `max_gates = 0` also leaves ordinary suites uncapped. The limit is re-read on every poll,
    so a changed pin or a
    changed headroom reaches runs already queued.  A freed turn goes to the first waiter
    in rank (`_gate_waiter_before`), whether
    `--first` or not: a suite takes a free turn only when no waiter
    ranks before it, and a lander's wait counts from the start of its first landing
    wait.
    A home config this cannot read -- it is read here, mid-run, so one hand-edit
    typo would fail the next suite of every running run -- means a derived count,
    and a log line naming the problem.
    A check running while this thread already holds a turn takes no second one.
    A command naming AK_SHARD gets as many places as the derived limit fits, using its
    repository's measured cost when available: it takes one turn free now, then the others free
    now and those freed later while it ranks first, one for each piece waiting for one, each
    running one piece at a time, and once its last piece has started gives back each one a piece
    ends on, but one (`_GateHold`, `_Pieces.spare`, `run_suite`).
    Such a suite runs here on a turn free now where this host's work marks hold `tests`, and
    asks a helper only for pieces that wait for another: the home first, another machine only when
    it has no room (the owner, 24 Nov 2026), and only for a piece it ends sooner, as a laptop's
    suites took 44 minutes to the home's 25 (4 Dec 2026; `_Pieces.useful`).  Otherwise one
    the helper has room for (`helper.start`) takes no turn here; one that waits asks it again
    each poll, and goes there once it has room.
    """
    if _in_gate():
        yield
        return
    _GATE_HELD.away, _GATE_HELD.here, elsewhere = None, None, None
    _GATE_HELD.trees = trees = {}    # one reusable checkout per helper
    _GATE_HELD.retired = retired = []
    _GATE_HELD.prepared = {}
    _GATE_HELD.parcels = parcels = {}
    record = ExitStack()
    try:
        _GATE_HELD.home = lambda command, path=log_path, **kw: _acquire_gate_turn(
            run_dir, path, log, command, cwd, context=context, **kw)
        sharded = command and cwd and names_shard(command)
        hold = _GATE_HELD.hold = _first_turn(command) if sharded and not defer else None
        if sharded:    # even a helper joining later shares the list's AK_TIMES
            _, times = record.enter_context(_record(cwd, commit=commit))
            if defer:
                _GATE_HELD.first = ()    # between commands until the suite is reached
                yield
                return
            cost = hold.cost if hold else suite_cost(command, cwd, run_dir)[1:]
            _GATE_HELD.first = command, cost
        if sharded and not hold:
            line, files = pinned(command, times)
            def ask(say):
                _GATE_HELD.away, _GATE_HELD.here = helper.start(
                    *cost, cwd, say, line, files=files, prepared=_GATE_HELD.prepared, trees=trees,
                    **({"commit": commit} if commit else {}))
                return _GATE_HELD.away
            if not ask(log or (lambda line: None)):
                def elsewhere():
                    # Asked each poll: what it says shows once the suite goes, not each look's
                    # warning.
                    said = []
                    if ask(said.append) and log is not None:
                        for line in said:
                            log(line)
                    return _GATE_HELD.away
            if _GATE_HELD.here and log is not None:
                log(f"suite runs here: {_GATE_HELD.here}")
        # A suite gone to a helper takes no turn here: those are for what cannot leave this host.
        if not (_GATE_HELD.hold or _GATE_HELD.away):
            _GATE_HELD.hold = _GATE_HELD.home(command, elsewhere=elsewhere)
        yield
    finally:
        record.close()
        _GATE_HELD.first = _GATE_HELD.trees = _GATE_HELD.retired = None
        _GATE_HELD.prepared = _GATE_HELD.parcels = _GATE_HELD.seen = None
        _GATE_HELD.away = _GATE_HELD.home = _GATE_HELD.here = None
        release_turn()
        for tree in (*retired, *trees.values()):
            _finish_suite(tree, parcels)


@contextmanager
def _record(cwd=None, env=None, *, commit=None, snapshot=None):
    """Read the repository ID and test times once for all pieces, those of `commit` where they
    run that. A suite inside another's turn (`gate_turn`) uses the same snapshot already sent to
    its helper, and a caller with one already read (`roundloop._run_chosen_groups`) scopes it for
    this thread's run."""
    previous = getattr(_GATE_HELD, "times", None)
    if snapshot is None and previous is not None:
        yield previous
        return
    _GATE_HELD.times = snapshot or suite_times.snapshot(cwd, env=env, ref=commit or "HEAD")
    try:
        yield _GATE_HELD.times
    finally:
        _GATE_HELD.times = previous


SUITE_CONTROLS = ("AK_HEAVY_TURN", "AK_SHARD", "AK_ONLY", "AK_FAILED", "AK_RAN", "AK_FLAKY",
                  "AK_NOT_THERE", "AK_TIMES", "AK_STARTED")


def suite_env(git_env=None):
    """A done-when command's environment, `AK_HEAVY_TURN=1` only while this thread holds a turn.

    A suite that queues behind a host-wide lock of its own would hold the turn for as long as
    another copy holds that lock; told it holds one, it says busy at once instead, exit
    `SUITE_BUSY`, and `busy_turn` gives the turn back.  Never inherited: a loop started below
    a suite holds none of that suite's turn, nor its share, record or test lists.
    """
    env = gitcall.run_child_env()
    if env.get(gitcall.PROJECT_ADDOPTS) != gitcall.addopts_digest(env):
        env.pop("PYTEST_ADDOPTS", None)
        env.pop(gitcall.PROJECT_ADDOPTS, None)
    for key in SUITE_CONTROLS:
        env.pop(key, None)
    if git_env:
        # Let commands inside the checkout discover its own .git rather than an inherited repo.
        for key in git_env:
            env.pop(key, None)
    if getattr(_GATE_HELD, "hold", None) is not None:
        env["AK_HEAVY_TURN"] = "1"
    return env


def pinned(command, times, only=None, *, here=False):
    """`command` as a piece runs it on the suite helper, which hands it no environment, and as a
    red stack's probe runs it there or here (land._probe): (its line, the files its parcel takes
    there, each by the variable piece.sh names it in). AK_TIMES names the record `times`, and
    AK_ONLY one listing the tests `only` names, for a piece that runs just those. Neither is in
    the line, which one argument must hold (helper.start). The check of a night's fix run names
    its own tests whatever `only` does, as its line does `here` (`nightly.selection`).

    No land._check looks at the checkout the piece runs in, a clone there or a probed stack's
    here: it checks that checkout itself and fails, as land._check does, if it changed, however
    the command exited, dropping the tests it named as not there, which say nothing of the tree
    it was given.
    """
    from . import nightly
    if night := None if here else nightly.selection(command):
        command, only = night
    files = {"AK_TIMES": times}
    if only is not None:
        files["AK_ONLY"] = "".join(f"{test}\n" for test in only)
    return (f"head=$(git rev-parse HEAD) || exit\nbash -c {shlex.quote(command)}\ncode=$?\n"
            '[ "$(git rev-parse HEAD)" = "$head" ] && git diff --quiet HEAD ||'
            ' { echo "the piece changed the checkout it tests" >&2;'
            ' : >"${AK_NOT_THERE:-/dev/null}"; [ "$code" != 0 ] || code=1; }\n'
            'exit "$code"'), files


@contextmanager
def selected_piece(cwd, command, tests, times, cost, *, here=False, **asked):
    """Prepare one pinned piece. Yield its machine, why none took it and its one run.
    `asked` goes to `helper.start`.
    A local probe uses the same script and reports. The caller decides what they prove."""
    script, files = pinned(command, times, only=tests, here=here)
    away, why = (None, "") if here else helper.start(
        *cost, cwd, lambda _: None, script, one=True, files=files, **asked)
    attempts = []

    def run(limit, used, *, flaky=False, **how):
        named = {"ran": [], "failed": [], "absent": []}
        if flaky:
            named["flaky"] = []
        if away:
            code, _, killed = worker.limited(helper.piece(away, "1/1", script), limit,
                                             env=suite_env(), **how)
            attempts.append((used, code))
            if not killed and code == helper.SHORT:
                # Raising the floor is only a scheduling hint; an I/O error never hides the outcome.
                with suppress(OSError):
                    helper.short(away)
            if not killed and ran_to_end(code):
                named = helper.report_names(away, "1/1", named)
        else:
            code, _, killed = worker.boxed(
                ["bash", "-c", script], limit, used=used, times=times, only=tests,
                env={**suite_env(), "AK_SHARD": "1/1"}, **named, **how)
        return code, killed, named

    run.places = getattr(away, "count", None)
    try:
        yield away and away.alias, why, run
    finally:
        if away:
            # Each selected group has its own tree. Only its one completed check owns 1/1.
            ended, code = attempts[0] if len(attempts) == 1 else (None, None)
            _finish_one(away, ended if ended and ran_to_end(code) and ended.get("exit") == code else None)


def busy_turn(run_dir, log_path, log, command=None, cwd=None):
    """A heavy suite said busy: give its turn back for a poll, then queue for one again.

    Its own lock is another copy's, and every other suite on the host can use the turn
    meanwhile.  The poll holds no turn and no waiting mark, so no waiter ranks behind it;
    after it the suite queues as a new waiter, and its log reads as it did once it has a
    turn.  Returns the seconds that queueing took, which no ceiling is charged with; the
    poll is, so a suite that only ever says busy still ends.
    """
    hold, _GATE_HELD.hold = getattr(_GATE_HELD, "hold", None), None
    if hold is not None:
        hold.release()
    run_record.stop_check(run_dir)
    with check_activity.waiting("busy"):
        time.sleep(GATE_POLL)
    if hold is None:
        return 0.0
    began = time.monotonic()
    _GATE_HELD.hold = _acquire_gate_turn(run_dir, log_path, log, command, cwd,
                                         context=hold.context, keep_log=True)
    return time.monotonic() - began


def flaky_key(line):
    """Ignore varying values without depending on a suite's failure words.

    Absolute paths can have a different temporary root on each run; relative test names stay.
    """
    return re.sub(r"(?<![\w.])/[^\s'\"`<>]+|"
                  r"\b(?:0x[0-9a-f]+|[0-9a-f]{8,}(?:-[0-9a-f]+)*)\b|"
                  r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", "<varying>", line, flags=re.I)


class Unsharded(str):
    """Run locally with AK_SHARD unset. Even a single piece on the helper gets 1/1."""


def names_shard(command):
    return not isinstance(command, Unsharded) and re.search(r"\bAK_SHARD\b", command) is not None


EXPORTS = "export AK_ONLY="


def exporting(only, command):
    """`command` running just the tests the file `only` names, wherever a shell runs the line."""
    return f"{EXPORTS}{shlex.quote(str(only))}; {command}"


def exported(cmds):
    """Names handed to commands by `exporting`, or None to skip timing on a read error."""
    asked = set()
    for cmd in cmds:
        if cmd.startswith(EXPORTS):
            words = shlex.shlex(cmd.removeprefix(EXPORTS), posix=True, punctuation_chars=";")
            words.whitespace_split = True
            try:
                asked.update(worker.names(Path(next(words, ""))))
            except ValueError:      # a quote left open: no line of `exporting`'s
                continue
            except OSError:
                return None
    return asked


def ran_to_end(code):
    """Whether a suite command's recorded `exit` is its runner's own ending, red or green: none
    from a check stopped (None), a busy suite (`SUITE_BUSY`), `timeout(1)` (`worker.TIMEOUT` or
    125), the shell (126, 127), a signal (below 0, or 128 and up) or a helper that lost the piece
    (`helper.GONE`, `helper.FULL`)."""
    return code in range(worker.TIMEOUT) and code != SUITE_BUSY


def _suite_cost_path(command, repo):
    key = hashlib.sha256(f"{repo}\n{command}".encode("utf-8", "surrogateescape")).hexdigest()
    return config.STATE / f"suite-{key}.json"


def suite_cost(command, cwd, run_dir):
    """A repository and suite's measured scheduling cost, each part the initial estimate
    until a finished suite measured it."""
    state = run_record.read_state(run_dir) or {} if run_dir else {}
    repo = Path(state.get("repo") or gitcall.main_checkout(cwd)).resolve()
    path = _suite_cost_path(command, repo)
    cost = read_suite_cost(path)
    def measured(name, estimate):
        value = cost.get(name)
        # `+` makes a measure no more than the estimate a plain number too, no `_Estimate`.
        return +max(estimate, value) if _a_cost(value) else estimate
    return path, measured("cpus", HEAVY_CPUS), measured("mem_mb", HEAVY_MEM_MB)


def _a_cost(value):
    return run_record.finite_number(value) and value > 0


def _chosen_samples(cost, name):
    samples = cost.get(name)
    return [s for s in samples if _a_cost(s)] if isinstance(samples, list) else []


def chosen_cost(path, mem):
    """Peak MiB and, once this command has passed whole, the 75th percentile setup seconds."""
    cost = read_suite_cost(path)
    peak = max(_chosen_samples(cost, "chosen_mb"), default=mem)
    setup = cost.get("chosen_setup")
    if (_a_cost(cost.get("green_seconds")) and isinstance(setup, list)
            and len(setup) == CHOSEN_RUNS and all(map(_a_cost, setup))):
        return peak, sorted(setup)[3 * CHOSEN_RUNS // 4 - 1]
    return peak, None


def keep_chosen_cost(path, peak, setup):
    samples = {"chosen_mb": peak, "chosen_setup": setup}
    if any(map(_a_cost, samples.values())):
        with suppress(OSError), watch.state_lock():
            cost = read_suite_cost(path)
            write_suite_cost(path, {
                name: (_chosen_samples(cost, name) + [value])[-CHOSEN_RUNS:]
                for name, value in samples.items() if _a_cost(value)})


def _long_pairs(path, cpus):
    """How many whole pairs of pieces, each at least LEAST_PIECE long at `cpus`, the work this host
    did for the suite costed at `path` in its last green whole check fills, 0 where none was
    measured."""
    cost = read_suite_cost(path)
    green = cost.get("green_seconds"), cost.get("green_cpus")
    if not all(map(_a_cost, green)):
        return 0
    # Each as its decimal was kept: floats put 2700 s at 0.7 CPUs over 1.05 just under 1800 s.
    seconds, used, price = (Fraction(str(value)) for value in (*green, cpus))
    alone = int(seconds * used / price)    # the seconds as one piece
    return alone // (2 * LEAST_PIECE) if _a_cost(alone) else 0


def green_seconds(command, cwd):
    """How long `command` took in the last green whole check running it (`checked_green`), 0
    where none was measured."""
    return _green(command, cwd, "green_seconds")


def green_cpus(command, cwd):
    """How many processors `command` used on this host through that check, 0 where none was
    measured."""
    return _green(command, cwd, "green_cpus")


def _green(command, cwd, name):
    value = read_suite_cost(suite_cost(command, cwd, None)[0]).get(name)
    return value if _a_cost(value) else 0


def checked_green(cwd, took):
    """Keep each command's green price and the Git store that measured it in one write.
    Return the cost paths written, by command, for the split run's receipt.
    `took` gives elapsed and local CPU seconds per command from `run_done_when`. A piece
    the suite helper ran used no CPU here. A stopped git raises after all prices are kept."""
    paths = {}
    stopped = None
    for command, (seconds, cpu) in took.items():
        cpus = cpu / seconds if seconds else 0
        try:
            # Its Git reads stay outside the lock every cost write waits on.
            source = verification_admission.source(cwd, command, seconds, cpus)
        except gitcall.Stopped as stop:
            source, stopped = None, stop
        except run_record.StopRequested:
            raise
        except Exception:
            source = None    # an unidentifiable price still replaces the previous one
        try:
            with watch.state_lock():
                path = suite_cost(command, cwd, None)[0]
                write_suite_cost(path, {
                    "green_seconds": seconds, "green_cpus": cpus, "green_source": source})
                paths[command] = path
        except OSError:
            pass    # a length not kept leaves the last one
    if stopped:
        raise stopped
    return paths


def read_suite_cost(path):
    try:
        cost = json.loads(path.read_text())
        return cost if isinstance(cost, dict) else {}
    except (OSError, ValueError):
        return {}


def quiet_runs(cost):
    """The longest each of a suite's last measured runs went without output, oldest first."""
    quiet = cost.get("quiet")
    return [seconds for seconds in quiet if type(seconds) in (int, float)
            and math.isfinite(seconds) and seconds >= 0] if isinstance(quiet, list) else []


def quiet_window(command, cwd, run_dir, silence):
    """The silence that stops `command` sooner than `silence`, at its suite's pace: three times
    the longest any of its last 20 measured runs went without output, five minutes at least,
    where that fits in `silence` twice.  A command or piece it stops goes once more, alone,
    with the rest of `silence` (`run_suite`, `run_done_when`): a hang waits no longer than one
    window did, and a quiet stretch the suite never had passes on that second go.  None where
    the suite has no such pace: `silence` holds, and stops a command for good; a piece still
    goes once more (`run_suite`)."""
    quiet = quiet_runs(read_suite_cost(suite_cost(command, cwd, run_dir)[0]))
    window = max(QUIET_FLOOR, QUIET_TIMES * max(quiet, default=0))
    return window if len(quiet) >= QUIET_RUNS and 2 * window <= silence else None


def write_suite_cost(path, updates):
    """Called under the lifecycle lock so measurements keep the split-run receipt."""
    cost = read_suite_cost(path)
    cost.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as saved:
        json.dump(cost, saved)
    Path(saved.name).replace(path)


def inherit_suite_cost(command, source, cwd, *, exact=False):
    """`command` takes each part of `source`'s cost on record (`cpus`, `mem_mb`) it has no
    measure of its own for, `source` a suite of the same repository: a part `source` has none of
    stays the initial estimate, and `command`'s first measured pass replaces the rest as any
    measure.  The lander gives a rewritten `tests:` line the target's, as there ak first meets a
    suite nobody measured, beside the one it replaces (`land._landing_checks`); a failed night's
    fix seeds its `AK_ONLY` command under the exact checkout on its launch receipt (`exact=True`)."""
    if (not isinstance(command, str) or not command.strip()
            or not isinstance(source, str) or not source.strip()
            or command == source):
        return
    try:
        raw = os.fspath(cwd)
        if not isinstance(raw, str) or not raw:
            return
        repo = Path(raw if exact else gitcall.main_checkout(raw)).resolve()
        path, from_path = _suite_cost_path(command, repo), _suite_cost_path(source, repo)
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except (config.Error, OSError, RuntimeError, TypeError, ValueError):
        return
    try:
        with watch.state_lock():
            own, given = read_suite_cost(path), read_suite_cost(from_path)
            given = {name: given[name] for name in ("cpus", "mem_mb")
                     if _a_cost(given.get(name)) and not _a_cost(own.get(name))}
            if given:
                write_suite_cost(path, given)
    except (run_record.StopRequested, gitcall.Stopped):
        raise
    except OSError:
        pass    # a cost not given keeps the initial estimate


_PIECE_REPORTS = ("AK_RAN", "AK_FAILED", "AK_NOT_THERE", "AK_FLAKY")


def check_suite_pieces(_argv=()):
    """`ak pieces`, the split run's check (`split_suite_run`): its branch's `tests:` line, never
    the target's fallback, as pieces 1/3, 2/3 and 3/3 at once, each naming what it ran in a file
    of its own (`AK_RAN`), then whole as one piece (1/1) and with `AK_SHARD` unset. Each test
    must appear once in each whole run and once among the pieces (`unlike`). All but the two
    whole runs get the recorded times as delivery hands them (`AK_TIMES`). Every invocation gets
    its own report paths (`AK_RAN`, `AK_FAILED`, `AK_NOT_THERE`, `AK_FLAKY`), and any existing
    report unreadable as a regular file or naming unexpected failures, absent tests or flakes
    fails the proof.  Then as one piece with `AK_ONLY` listing named tests (one, and two where
    the suite holds them), which must pass and name just those as run (`AK_RAN`) with none failed
    (`AK_FAILED`), flaky (`AK_FLAKY`) or not there (`AK_NOT_THERE`); listing just a test none of
    them named, ended by its runner (`ran_to_end`) and naming just it as not there; and listing
    both together, naming just the first as run, just the second as not there, and nothing else
    as failed or flaky, exiting 0 or ending by its runner attributing the failure to just that
    absent test in `AK_FAILED`: ak retries a red piece's tests so, and narrows a red line by them
    (`passes_what_it_holds`)."""
    command = gitcall.declared(Path.cwd(), "tests")
    if not command or not names_shard(command):
        raise SystemExit("The branch's tests: line must name AK_SHARD")
    env = suite_env()
    times = suite_times.handed(Path.cwd())

    def sample(names):
        shown = list(dict.fromkeys(names))
        return ", ".join([repr(name) for name in shown[:5]]
                         + [f"{len(shown) - 5} more"] * (len(shown) > 5))

    def read_report(trial, key, path):
        # Each nonblank line as written, byte for byte, as often as written: a line ends at a
        # newline, after a carriage return or not, as runners write either; a carriage return
        # or Unicode line separator elsewhere is the name's own.  Absent reports mean none; any
        # existing path unreadable as a regular file (symlink, dir, fifo, unreadable) fails.
        try:
            with config.open_regular(path, nofollow=True) as fh:
                raw = fh.read()
        except FileNotFoundError:
            return []
        except OSError as exc:
            why = exc.strerror or "not a regular file"
            raise SystemExit(f"{trial}: cannot read {key} as a regular file ({why})")
        return [line for line in re.split(r"\r?\n", raw.decode(
            errors="surrogateescape")) if line.strip()]

    def read_reports(trial, box):
        return {key: read_report(trial, key, box[key]) for key in _PIECE_REPORTS}

    def refuse_unexpected(trial, got, allowed=()):
        allow = dict(allowed)
        for key in ("AK_FAILED", "AK_NOT_THERE", "AK_FLAKY"):
            extra = [name for name in got[key] if name not in allow.get(key, ())]
            if extra:
                raise SystemExit(f"{trial} reported unexpected {key}: {sample(extra)}")

    with tempfile.TemporaryDirectory() as scratch:
        def timed(label):
            # A copy each: what one run writes there reaches no other.
            path = Path(scratch, f"{label}-AK_TIMES")
            path.write_text(times)
            return {**env, "AK_TIMES": str(path)}

        def report_box(name, *, named_ran=False):
            return {key: Path(scratch, f"{name}-{key}" if named_ran or key != "AK_RAN" else name)
                    for key in _PIECE_REPORTS}

        boxes = {index: report_box(index) for index in "123"}
        pieces = [subprocess.Popen(["bash", "-c", command], env={
            **timed(index), "AK_SHARD": f"{index}/3",
            **{key: str(path) for key, path in boxes[index].items()}})
            for index in boxes]
        codes = [piece.wait() for piece in pieces]
        for index, code in enumerate(codes, 1):
            if code:
                raise SystemExit(f"Piece {index}/3 failed (exit {code})")
        piece_ran = []
        for index, box in boxes.items():
            trial = f"piece {index}/3"
            got = read_reports(trial, box)
            refuse_unexpected(trial, got)
            piece_ran.extend(got["AK_RAN"])

        def whole(label, trial, **controls):
            box = report_box(label)
            code = subprocess.run(["bash", "-c", command], env={
                **env, **controls, **{key: str(path) for key, path in box.items()}}).returncode
            if code:
                raise SystemExit(f"{trial} failed (exit {code})")
            got = read_reports(trial, box)
            refuse_unexpected(trial, got)
            if not got["AK_RAN"]:
                raise SystemExit(f"{trial} named no tests in AK_RAN")
            return got["AK_RAN"]

        named = whole("whole", "whole run (AK_SHARD=1/1)", AK_SHARD="1/1")
        off = unlike(piece_ran, named)
        if off:
            raise SystemExit("Pieces 1/3, 2/3 and 3/3 together, and the line run as one piece "
                             "(1/1), must each name every test once in AK_RAN; times named by "
                             "the pieces/the whole: " + off)
        unsharded = whole("unsharded", "unsharded run (AK_SHARD unset)")
        off = unlike(named, unsharded)
        if off:
            raise SystemExit("Both whole runs must name every test once in AK_RAN. "
                             "Counts with AK_SHARD=1/1 and with AK_SHARD unset: " + off)

        def only(label, tests):
            box = {"AK_ONLY": Path(scratch, f"{label}-AK_ONLY"),
                   **report_box(label, named_ran=True)}
            box["AK_ONLY"].write_bytes(
                "".join(f"{test}\n" for test in tests).encode(errors="surrogateescape"))
            code = subprocess.run(["bash", "-c", command], env={
                **timed(label), "AK_SHARD": "1/1",
                **{key: str(path) for key, path in box.items()}
            }).returncode
            trial = f"AK_ONLY ({label}: {tests!r})"
            return trial, code, read_reports(trial, box)

        asked, lacked = named[0], max(named, key=len) + "-not-there"   # longer than any named
        # which tests, not how often: a suite of parts may name an absent test once in each
        for label, tests in (("one", [asked]), *(("two", named[:2]),) * (len(named) >= 2)):
            trial, code, got = only(label, tests)
            refuse_unexpected(trial, got)
            if code or set(got["AK_RAN"]) != set(tests):
                raise SystemExit(f"Given AK_ONLY listing {tests!r}, the line must pass, running "
                                 "just those and naming them in AK_RAN (none in AK_FAILED, "
                                 "AK_NOT_THERE or AK_FLAKY)")
        trial, code, got = only("missing", [lacked])
        refuse_unexpected(trial, got, {"AK_NOT_THERE": {lacked}, "AK_FAILED": {lacked}})
        if not ran_to_end(code) or got["AK_RAN"] or set(got["AK_NOT_THERE"]) != {lacked}:
            raise SystemExit(f"Given AK_ONLY listing {lacked!r}, the line must end by its runner, "
                             f"running nothing and naming just {lacked!r} in AK_NOT_THERE "
                             "(nothing else in AK_FAILED, none in AK_FLAKY)")
        trial, code, got = only("both", [asked, lacked])
        refuse_unexpected(trial, got, {"AK_NOT_THERE": {lacked}, "AK_FAILED": {lacked}})
        if (set(got["AK_RAN"]) != {asked} or set(got["AK_NOT_THERE"]) != {lacked}
                or code and not (ran_to_end(code) and set(got["AK_FAILED"]) == {lacked})):
            raise SystemExit(f"Given AK_ONLY listing {asked!r} and {lacked!r}, the line must run "
                             f"just {asked!r}, naming it in AK_RAN, and name just {lacked!r} in "
                             "AK_NOT_THERE (exiting 0, or ending by its runner naming just "
                             f"{lacked!r} in AK_FAILED and none in AK_FLAKY)")
    return 0


def unlike(pieces, whole):
    """Each test `pieces` or `whole` names other than once, as `test pieces/whole` with how often
    each named it, the first five and how many more: missing, extra and repeated alike; "" where
    none."""
    pieces, whole = Counter(pieces), Counter(whole)
    off = [f"{test!r} {pieces[test]}/{whole[test]}" for test in pieces | whole
           if (pieces[test], whole[test]) != (1, 1)]
    return ", ".join(off[:5] + [f"{len(off) - 5} more"] * (len(off) > 5))


def split_suite_run(directory, state, command, seconds, path, log):
    """Ask the session behind this green landing check to split a whole suite that alone outlasts
    the median change's time from approval to live.
    The receipt lives with the green length, shared by every checkout of the repository."""
    budget = min(delivery_latency.TARGETS)
    if names_shard(command) or seconds <= budget:
        return
    # The follow-up can outlive the version that scheduled it.
    check = shlex.join([str(versions.installed_ak()), "pieces"])
    text = (f"The repository's test suite ran whole for {seconds:g} seconds, longer than the "
            f"{budget:g} the median change has from approval to live:\n"
            f"```bash\n{command}\n```\n\n"
            "Make the `tests:` line in AGENTS.md's front matter, added where missing, run only its "
            "`AK_SHARD=k/N` share (1-based), and everything when unset. Keep every existing test. "
            "Use the test runner's own sharding where it has one: "
            "jest, vitest and playwright take `--shard=k/N`; pytest can select by a "
            "conftest option. Otherwise split the test file list by position. Where the runner can "
            "split by duration, balance the pieces by the file `AK_TIMES` names, ak's frozen "
            "JSON map of each test's recorded label to its seconds, the same for every piece "
            "and possibly empty. A test without a time there still runs; where the runner's own "
            "split is safer, use that. Pieces share no temp dir, port, database or other file; "
            "together they run every test exactly once.\n\n"
            f"For ak to know its tests, {suite_times.RUNNER}. It names them one a line, in the "
            "names the suite itself writes: each test it ran in the file `AK_RAN` names, "
            "each that failed in the file `AK_FAILED` names, and a test file that cannot be "
            "loaded in both. With `AK_ONLY` "
            "set it runs just the tests that file lists, by those same names, and names each "
            "of them it does not have in the file `AK_NOT_THERE` names. Each file is read or "
            "written only where its variable is set.\n\n"
            "Keep the check below. It runs this branch's own `tests:` line as pieces "
            "1/3, 2/3 and 3/3 at the same time, then with `AK_SHARD=1/1` without `AK_TIMES`, "
            "then with `AK_SHARD`, `AK_ONLY` and `AK_TIMES` unset. Both whole runs and the "
            "pieces together must pass and name the same nonempty set of tests, each once. "
            "Last, it runs the line as one piece with "
            "`AK_ONLY` listing named tests (which must pass), one none of them named, and "
            "both together.\n")
    try:
        handback.start_followups(state, directory, log, split={
            "command": command, "text": text, "check": check, "cost": str(path)})
    except Exception as exc:    # the check it follows stands, whatever stopped the start
        log(f"WARN could not start the suite split: {exc}")


def tidied(path):
    """(the tidy runs of the suite costed at `path` in the last 90 days, each with the `files` it
    had and when it started, the last day's run or None)."""
    now = time.time()
    had = [each for each in read_suite_cost(path).get("tidy_runs", [])
           if now - each["at"] <= 90 * 86400]
    return had, next((each["run"] for each in had if now - each["at"] < 86400), None)


def tidy_suite_run(directory, state, command, cwd, path, log):
    """Ask the session behind this green landing check, on the checkout `cwd`, to make a group of
    like tests cheaper, where the suite is cut into pieces and at its ceiling: the costliest file
    no such run had in 90 days and those most like it, one run a day."""
    try:
        if not names_shard(command) or not suite_times.at_ceiling(cwd, "HEAD"):
            return
        had, today = tidied(path)
        times = {name: took for name, took in suite_times.recorded(cwd, "HEAD").items()
                 if suite_times.runner_path(name)}
        fresh = times.keys() - {file for each in had for file in each["files"]}
        if today or not fresh:
            return
        first = min(fresh, key=lambda file: (-times[file], file))
        (_, alike), = alike_tests.nearest(cwd, "HEAD", "HEAD", sorted(fresh - {first}),
                                          [first], most=29)
        files = [first, *alike]
        target = (state.get("target") or state["base"]).removeprefix("origin/")
        default = gitcall.default_base(cwd, log).removeprefix("origin/")
        check = shlex.join([str(versions.installed_ak()), "cheaper",
                            *(["--target", target] if target != default else []), *files])
        text = ("The test suite is at its ceiling, ten minutes of all this machine's processors. "
                "These test files are alike, each with its last recorded seconds:\n\n"
                + "".join(f"- `{file}`: {times[file]:g} s\n" for file in files) +
                "\nTogether these files take half as long as today. Share one set-up, wait for the "
                "event instead of for a time, and take a test out only where another one catches "
                "the same fault: for each, put the fault it was written for back in and name the "
                "test that fails.\n\n"
                "Keep the check below. It runs these files and every other test file your commits "
                "change, as the target's tip and as this branch holds them, at the same time: both "
                "must pass, this branch in two thirds of the target's seconds at most.\n")
        handback.start_followups(state, directory, log, tidy={
            "command": command, "text": text, "check": check, "cost": path, "files": files})
    except Exception as exc:    # the check it follows stands, whatever stopped the start
        log(f"WARN could not start the run that makes tests cheaper: {exc}")


def check_cheaper(argv):
    """`ak cheaper [--target BRANCH] FILE…`, the tidy run's check (`tidy_suite_run`): those files
    and every other test file the branch changes, as the target's tip (the default branch's)
    holds them in a checkout of its own and as the branch does here, run at the same time, so a
    busy machine slows both alike.  Each side runs as one piece by name and must pass, naming
    and timing each file but those it names as holding no test (`AK_NOT_THERE`); the branch's
    seconds are at most two thirds of the target's.  One of the target's own commits, unchanged,
    fails before any test runs."""
    from . import prompts, roundloop
    here, given = Path.cwd(), argv[:1] == ["--target"]
    # This command and its runners work in two checkouts. Let each find its own .git.
    for key in gitcall.base_env(here):
        os.environ.pop(key, None)
    ref = f"origin/{argv[1]}" if given else gitcall.default_branch(here, print)[1]
    target = gitcall.branch_name(ref)
    tip = gitcall.base_tip(here, ref)
    # A red landing check is repeated on the target's commits (`roundloop.target_fails`): with no
    # change there to be faster, both sides' tests would take up to an hour for nothing.
    if (gitcall.git_out(here, "merge-base", "--is-ancestor", "HEAD", tip)[0] == 0
            and not gitcall.git(here, "status", "--porcelain", "--untracked-files=normal")):
        raise SystemExit(f"This is a commit of {target} with no change: nothing to compare")
    argv = argv[2 * given:]
    changed = gitcall.git_bytes(here, "diff", "--name-only", "--no-renames", "-z", f"{tip}...HEAD")
    files = sorted({*argv, *filter(prompts.test_named, changed.split("\0"))})
    ready, sides, took = [], [], []
    with tempfile.TemporaryDirectory(prefix="cheaper-") as scratch:
        checkout = Path(scratch, "checkout")
        roundloop._check_checkout(here, checkout, tip)
        for side, root in (("target", checkout), ("here", here)):
            asked = [file for file in files if (root / file).is_file()]
            only, *told = (Path(scratch, f"{side}-{key}") for key in (
                "AK_ONLY", "AK_RAN", "AK_FAILED", "AK_NOT_THERE"))
            only.write_text("".join(f"{file}\n" for file in asked), errors="surrogateescape")
            # Handed over as every suite's is: a runner may print its times only where ak gives it these.
            record = Path(scratch, f"{side}-AK_TIMES")
            record.write_text(suite_times.handed(root))
            env = {**suite_env(), "AK_SHARD": "1/1", "AK_TIMES": str(record),
                   **{path.name.removeprefix(f"{side}-"): str(path) for path in (only, *told)}}
            # a branch that took each of its files out has nothing to run
            command = (gitcall.declared(root, "tests") or "false") if asked else "true"
            ready.append((side, root, asked, told, env, command))
        # Only once both sides' files are written: a write that fails leaves no suite running.
        for side, root, asked, told, env, command in ready:
            log = Path(scratch, f"{side}.log")
            with log.open("wb") as output:
                proc = subprocess.Popen(["bash", "-c", command], cwd=root, env=env, stdout=output,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            sides.append((side, asked, told, log, log.open(errors="replace"), proc))
        # Shown as it comes, or its silence stops this check, and each line under its side's
        # name, or the gate would keep the target's seconds as this branch's (`suite_times.keep`).
        ended = False
        while not ended:
            time.sleep(0.1)
            ended = all([proc.poll() is not None for *_, proc in sides])
            for side, *_, shown, _ in sides:
                sys.stdout.writelines(f"{side}: {line}" for line in shown)
            sys.stdout.flush()
        for side, asked, told, log, shown, proc in sides:
            shown.close()
            times = suite_times.by_file(suite_times.measured(log))
            ran, failed, absent = (suite_times.by_file(dict.fromkeys(
                path.read_text(errors="surrogateescape").split("\n")
                if path.is_file() and not path.is_symlink() else (), 0)) for path in told)
            # a set-up file or a snapshot can be named like a test: only the runner knows
            missing = [file for file in asked
                       if file not in (times if file in ran else absent)]
            if missing or not passes_what_it_holds(proc.returncode, asked, ran, failed, absent):
                raise SystemExit(f"{side}: exit {proc.returncode}; must pass, timing each file and "
                                 "naming it in AK_RAN, or in AK_NOT_THERE where it holds no test; "
                                 f"missing: {', '.join(missing) or 'none'}")
            took.append(round(math.fsum(times.get(file, 0) for file in asked), 6))
    before, after = took
    print(f"{before:g} s on {target}, {after:g} s here")
    if not before or round(3 * after, 6) > round(2 * before, 6):
        raise SystemExit("These tests must take at most two thirds of their time on the target")
    return 0


class _SuiteMeasure:
    """The CPU each box needed everywhere, a line's checker included, over the seconds it ran;
    memory, swap included and less the file cache reclaim frees, where a cgroup is this run's or
    holds only this process."""

    def __init__(self, run_dir):
        state = run_record.read_state(run_dir) or {} if run_dir else {}
        relative = host.process_cgroup() if state.get("scope") else None
        self.group = (host.cgroup_path(relative) if relative and
                      Path(relative).name in turns._scope_units(state["scope"])
                      else host.own_cgroup())
        self.cpu = []     # each box's CPU seconds (`box.cpu_seconds`) and the seconds it ran
        self.quiet = []   # and the longest each go went without output (`worker.limited`)
        self.baseline = host.held_mb(self.group, swap=True) if self.group is not None else None
        self.peak = self.baseline
        # a cap is the whole cgroup's, whoever else it holds
        self.cgroup = host.cgroup_path(relative) if (relative := host.process_cgroup()) else None
        self.ooms, self.kills = self.oom(), self.oom("oom_kill")
        self.mem_mb = 0   # what `save` recorded
        self.lock = threading.Lock()

    def oom(self, event="oom"):
        """How often this process's cgroup ran out of memory, or with `oom_kill` how many of
        its processes the kernel killed for it (`host.memory_events`)."""
        return host.memory_events(self.cgroup).get(event, 0) if self.cgroup is not None else 0

    def short(self):
        """Whether this process's cgroup ran out of memory, or the kernel killed in it for
        memory, since this measure began."""
        return self.oom() > self.ooms or self.oom("oom_kill") > self.kills

    def starved(self, code, kills):
        """Whether `code` is a SIGKILL while the kernel killed in this cgroup for memory more
        than the `kills` it had: a test may exit 137 on its own."""
        return code in (128 + signal.SIGKILL, -signal.SIGKILL) and self.oom("oom_kill") > kills

    def sample(self):
        if self.baseline is not None:
            held = host.held_mb(self.group, swap=True)
            if held is not None:
                with self.lock:
                    self.peak = max(self.peak, held)

    def save(self, path, pieces, places, green):
        """`pieces` the ones that ran here, each to its end, on `places` at once, or None where
        a place joined or stood empty mid-pass: a peak of fewer at once is no piece's memory.  A piece's CPU is
        what each needed while its box ran, so a place waited for or left empty counts none.
        A pass not `green` says nothing of what a piece needs: one red in its first seconds ran
        no whole length, and those seconds set the next pass's pieces."""
        if not green:
            return
        cost = {}
        ran = sum(seconds for _, seconds in self.cpu)
        if len(self.cpu) == pieces and ran > 0:
            cost["cpus"] = max(HEAVY_CPUS, sum(spent for spent, _ in self.cpu) / ran)
        if self.baseline is not None and places:
            cost["mem_mb"] = self.mem_mb = max(HEAVY_MEM_MB, (self.peak - self.baseline) / places)
        if not cost:
            return
        try:
            with watch.state_lock():
                write_suite_cost(path, cost)
        except OSError:
            pass    # a missing measurement keeps the initial estimate

    def overflowed(self, path, planned_mb):
        """A suite whose cgroup ran out of memory since this measure began (`host.memory_events`)
        costs at least twice the `planned_mb` it ran at, however its pieces ended: held memory
        stops at the cap, so no peak shows the overflow, and its next pass is cut smaller."""
        if self.oom() <= self.ooms:
            return
        try:
            with watch.state_lock():
                write_suite_cost(path, {"mem_mb": max(2 * planned_mb, self.mem_mb)})
        except OSError:
            pass

    def paced(self, path, pieces):
        """Once each of a run's `pieces` ran to its end, the longest any of its goes went
        without output joins the suite's pace, a retry's too: a pace it outgrew retires."""
        if len(self.quiet) < pieces:
            return
        try:
            with watch.state_lock():
                quiet = quiet_runs(read_suite_cost(path)) + [max(self.quiet)]
                write_suite_cost(path, {"quiet": quiet[-QUIET_RUNS:]})
        except OSError:
            pass


def flaky_record(command, failed, reruns, log_path, run_dir, log, how="failed", *, narrow=False):
    """Keep the whole failure, even when its distinguishing lines precede the output cap: the
    record's head, and those lines at most OUT_CAP bytes, for `flaky_text`."""
    with tempfile.NamedTemporaryFile(dir=run_dir or log_path.parent,
                                     prefix=f"{log_path.stem}-failed-",
                                     suffix=".log", delete=False) as saved:
        saved.write(failed)
    lines = [line for line in failed.decode("utf-8", errors="replace").splitlines()
             if line.strip()]
    # Different tests may have passed on different retries. A line from a failing
    # retry must not hide what distinguished a test's own pass.
    reran = None
    for output in reruns:
        keys = {flaky_key(line) for line in output.decode("utf-8", errors="replace").splitlines()}
        reran = keys if reran is None else reran & keys
    diff = "\n".join([line for line in lines if flaky_key(line) not in reran][:20])
    note = f"flaky: {command} {how}, then passed on its re-run"
    if narrow:
        note += " (named tests only)"
    if log is not None:
        log(f"done-when: {note}")
    return (f"{note}\nfailed output: {Path(saved.name).resolve()}",
            diff.encode()[:turns.OUT_CAP])


def flaky_text(record, cap=None):
    """A `flaky_record` as handed on, its distinguishing lines cut at `cap` bytes. No line ends
    blank: a record is what lies between two blank lines."""
    head, diff = record
    return "\n".join(filter(None, [head, diff[:cap].decode(errors="ignore").rstrip()]))


def shares(reds, others):
    """What each of `reds` red pieces, then each of `others` (green pieces and flaky records),
    hands on of the suite's PIECES_CAP, at most OUT_CAP each: the red pieces take theirs first, so
    one red piece keeps its whole OUT_CAP however many ran, and the others share the rest."""
    red = min(turns.OUT_CAP, turns.PIECES_CAP // max(reds, 1))
    return red, min(turns.OUT_CAP, (turns.PIECES_CAP - reds * red) // max(others, 1))


def go_label(shard, only, chosen=()):
    """How the log names a go of the piece `shard` by what it was handed: the piece, or with
    `only` just those of its tests: a quick set's own (`chosen`), those a go before named failed,
    or those and the `chosen` it never ran."""
    if only is None:
        return shard
    words = ("its failed tests alone" if not chosen else
             "its chosen tests" if len(chosen) == len(only) else "its failed and unrun tests")
    return f"{shard}, {words}"


def _in_tests(test, tests):
    """Whether `test` is one of `tests` or a part of one (`<test>::...` or `<test>#...`)."""
    return any(test == item or test.startswith((f"{item}::", f"{item}#")) for item in tests)


def _norm_test_label(name):
    """Normalize raw bytes and `./` segments conservatively for comparing PASS and AK_FAILED."""
    text = name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    parts = re.split(r"(::|#)", text, maxsplit=1)
    path, rest = parts[0], "".join(parts[1:])
    segments = [part for part in path.split("/") if part not in ("", ".")]
    norm = ("/" if path.startswith("/") else "") + "/".join(segments)
    return (norm or ("." if path else "")) + rest


def _test_file(test):
    """The normalized relative file `test` is or is in, None where its path names no one file."""
    from . import round_tests    # here, not at the top: it reaches this module
    path = landing._file(_norm_test_label(test))
    return path if round_tests._whole_file(path) and round_tests._literal_relative(path) else None


def _file_key(path):
    """Conservative key for comparing whether two paths can name one file on folding hosts."""
    return unicodedata.normalize("NFC", path.casefold())


def _flaked_files(flaked, ran):
    """The folded file keys `flaked` names, or None unless each is one whole file `ran` names
    once, under that spelling alone."""
    files, beside = list(map(_test_file, flaked)), list(map(_test_file, ran))
    if None in files + beside:
        return None
    keys, ran_keys = list(map(_file_key, files)), list(map(_file_key, beside))
    if any(_norm_test_label(name) != file or not suite_times.selected_ran(
            [name], [test for test, other in zip(ran, ran_keys) if other == key])
           for name, file, key in zip(flaked, files, keys)):
        return None
    return keys


def _without_failed_times(reports, failed, only=None):
    """`reports` with None for each time contradicted by tests the same invocation named in
    AK_FAILED, and for each of a file it was handed only a part of (`only`), which a runner can
    time under any label."""
    if not reports or not (failed or only):
        return reports
    bad, handed = (list(dict.fromkeys(map(_norm_test_label, tests or ())))
                   for tests in (failed, only))

    def contradicted(label):
        return _in_tests(label, bad) or any(
            item != label and _in_tests(item, (label,)) for item in bad + handed)

    return {label: None if contradicted(_norm_test_label(label)) else seconds
            for label, seconds in reports.items()}


def _output_pos(output):
    try:
        return output.tell()
    except (AttributeError, OSError):
        return None


def _needs_newline(output, start):
    """Whether `output` grew past `start` without ending in a newline."""
    if start is None:
        return bool(getattr(output, "pending", b""))
    try:
        if hasattr(output, "getvalue"):
            end = output.tell()
            return end > start and output.getvalue()[end - 1:end] != b"\n"
        output.flush()
        end = output.tell()
        if end <= start or not isinstance(getattr(output, "name", None), (str, os.PathLike)):
            return False
        with open(output.name, "rb") as stream:
            stream.seek(end - 1)
            return stream.read(1) != b"\n"
    except (AttributeError, OSError):
        return False


def _failure_report(failed, stream, start, text=""):
    """What AK_FAILED says even when the process exited zero, with named failures in the log."""
    if failed is None:
        return helper.LOST, text
    if not failed:
        return 0, text
    note = f"[named as failed (AK_FAILED): {' '.join(dict.fromkeys(failed))}]\n"
    if stream is not None:
        prefix = "\n" if _needs_newline(stream, start) else ""
        stream.write((prefix + note).encode("utf-8", "surrogateescape"))
        stream.flush()
    else:
        text += ("\n" if text and not text.endswith("\n") else "") + note
    return 1, text


def _shown_run(only, ran, failed):
    """Of the `failed` tests, those `ran`, the tests named as run (`AK_RAN`), shows ran: each so
    named itself or by a part of it, or inside one so named among `only` or their parts.  A test
    beside it, or one holding a test of `only`, shows nothing: a sibling runs, and a file loads,
    where a test is gone."""
    return [test for test in failed if any(_in_tests(name, [test]) or _in_tests(
        test, [name]) and _in_tests(name, only) for name in ran)]


def _selection_failures(only, ran, failed, absent, *, chosen=False):
    """A file's run shows its failed parts ran unless named absent. A chosen go also
    counts any test explicitly named both run and failed, even outside the selection."""
    eligible = [test for test in failed
                if (chosen and test in ran)
                or (_in_tests(test, only) and (test not in absent or test in ran))]
    return _shown_run(only, ran, eligible)


def _after_passed_alone(passed, failed):
    """The note above a red last go after `passed` passed run alone: `NEEDS_BEFORE` only when
    this go failed one of those tests again, else `PASSED_ALONE`."""
    return NEEDS_BEFORE if any(_in_tests(test, passed) for test in failed) else PASSED_ALONE


def unnamed(code, only, ran, output):
    """`code`, or 1 for a run of just the tests `only` lists that exited 0 without naming each
    one as run (`AK_RAN`): a runner may skip a name it does not know and exit 0."""
    missing = [test for test in only if test not in ran]
    if code or not missing:
        return code
    output.write(f"[not named as run (AK_RAN): {' '.join(missing)}]\n".encode())
    return 1


def unfinished(given, activity, failed, start=0, *, only=None, started=()):
    """Tests without a failure or a timed pass since `start`. Setup can stall before any
    start. Runners that write AK_RAN on completion can report starts in AK_STARTED."""
    if only is not None:
        active = set(started).difference(given) if started else set(given)
        given = (test for test in only if test in active)
    timed = suite_times.reported(activity, start)
    return [test for test in given if test not in timed and test not in failed]


def passes_what_it_holds(code, only, ran, failed, absent):
    """Whether the runner named each requested test as run or absent and showed none
    failing, even inside a file. A nonzero exit can be excused only for missing tests
    when the runner finished. A shell or signal can stop it before it knows what is missing."""
    there = [test for test in only if test not in absent]
    return (all(test in ran for test in there)
            and (code == 0 or ran_to_end(code) and len(there) < len(only))
            and not _selection_failures(only, ran, failed, absent))


def _whole_check(checked, kind, blamed, chosen, shard, only, known):
    """Whether a check is a whole `kind` check without known failures."""
    return (isinstance(checked, (tuple, list)) and len(checked) >= 3
            and checked[2] == kind and bool(blamed) == (kind == "landing")
            and not chosen and shard is None and only is None and not known)


def _attempt_unclear(code, killed, tests, only=None, ran=()):
    """Whether an attempt's runner result is unusable, and whether any failure name is invalid."""
    bad_failed = any(not suite_times.runner_path(t) for t in tests)
    unclear = (killed or not ran_to_end(code) or bad_failed
               or bool(code) != bool(tests)
               or bool(only) and (not set(tests) <= set(ran) <= set(only)
                                  or not code and set(ran) != set(only)))
    return bad_failed, unclear


def _local_cpu(used):
    if "local_cpu_seconds" in used:
        return used["local_cpu_seconds"]    # already summed per attempt
    # The box includes the command and children that outlived it. Older boxes report only
    # the command, and a partial reading must never cost less than the command alone.
    return max(used.get("cpu_seconds") or 0, used.get("box_cpu_seconds") or 0)


def run_suite(command, limit, *, confirmed=None, flaky=None, checked=None, known=(),
              blamed=False, git_env=None, **kwargs):
    """Run a suite and keep its named reds and flakes beside its check rows, its flakes alone
    where a verdict keeps its reds (`blamed`, `run_done_when`'s)."""
    reds = {}    # also where no caller asks: they decide which goes a suite's pieces get
    flakes = [] if flaky is not None or checked is not None else None
    try:
        with _record(kwargs["cwd"], env=git_env, commit=kwargs.get("commit")) as (project, times):
            return _run_suite(command, limit, project=project, times=times, confirmed=reds,
                              flaky=flakes, checked=checked, known=known, blamed=blamed,
                              git_env=git_env, **kwargs)
    finally:
        if confirmed is not None:
            confirmed.update(reds)
        if flaky is not None:
            flaky.extend(flakes)
        history.test_reds(checked, {} if blamed else reds, flakes, known)


def _run_suite(command, limit, *, cwd, activity, output, project, times, run_dir=None, log=None,
              on_wait=None, measure=False, shard=None, pieces=None, later=None, only=None,
              confirmed, flaky=None, named=None, timed=None, checked=None, asked=None,
              raw=None, absent=None, lacked=None, seen=None, missing=None, failures=None,
              replayed=None, used=None, known=(), chosen=None, blamed=False, clean_timings=None,
              commit=None, clashed=None, before_replay=None, spare_replay=None, helper_free=None,
              clean_start=None, git_env=None, append_summary=True, retrying=False,
              split_attempts=None, snapshot=None, concurrent=False, finish_all=False, owed=None,
              **kwargs):
    """One command, or all its opted-in pieces, with failed pieces retried alone.

    Callers keep one command and one outcome. Each piece has its own silence window;
    all attempts share the command's ceiling, and live output identifies its piece.
    A red piece whose runner ended it (`ran_to_end`) and that named its failed tests
    (`AK_FAILED`) retries just those first (`AK_ONLY`), here for one red on the suite helper too.
    With `shard` (`k/N`) one piece runs alone with that share set, as the lander probes the
    target's tip: on one turn, never split again, measuring nothing, its cost the suite's;
    with `only` too, just those of its tests, as one share, green only where the runner names
    each one as run (`AK_RAN`) and shows none failed (`_selection_failures`), its own exit
    kept in `raw`. `chosen`, a list on a quick set's every go (None on any other), those of
    them it hands as its own, not as named failed before, names the go in the log (`go_label`).
    `pieces`, a dict, gets each piece's result by share, including named failures, None for
    one killed at the limit, `OUT_OF_MEMORY` for one the kernel killed for memory and `SHORTENED`
    for one `owed` spared its whole replay.
    A measured whole command leaves `1/1` only if its last attempt ran out of memory.
    A piece its first go's silence stopped goes again, alone, after its siblings, which run on:
    a hang costs its piece, never the pieces that pass.  A later go silence stops is red in
    what it had begun and not ended (`unfinished`). A whole piece's hung
    tests run alone as any red piece's named tests do; one naming none stops its
    siblings, the suite red whole.  `later`, seconds, is set
    where the suite's pace stops its pieces sooner (`quiet_window`): the silence each piece's
    later goes have.  Without it each go has the whole silence: a suite has no pace where its
    pieces' ordinary quiet outgrew a part of it, so a part would stop pieces only slow.
    `confirmed`, a dict, gets by share the tests that failed every time they ran alone, twice
    or more, the last after every first go ended. One failure suffices for `known` or a test
    stopped for silence. A test that passed alone once is a flake of this tree. With
    `shard` and `only`, those of them its run named both as run and as failed (`AK_FAILED`)
    under the same rule: one the shell or a signal ended, or killed otherwise, repeats nothing;
    for a command not split, under `1/1`, those its completed failing run named as failed.
    `flaky`, a list, gets the tests that failed, then passed on this tree: those a command named
    so (`AK_FLAKY`), here or on the suite helper, and a red piece's named tests that passed run
    alone.  `named`, a list, gets those a failing run of the command as one piece (not split,
    or `shard`) named as failed, confirmed or not.
    `timed`, a dict, gets a split's passing times, the last printed of a test's winning, and None
    for a test none of its goes leaves a time (`_without_failed_times`).
    `raw` receives each piece's process exits by share, before checking coverage of `only`.
    `absent`, a list, gets with `shard` and `only` the tests the run named as not there where it
    passed what its tree holds (`passes_what_it_holds`), and none otherwise; `lacked`, a list,
    those of `only` it named as not there and not as run, however it ended; `seen`, `missing` and
    `failures`, lists, all tests it named as run (`AK_RAN`), those it named as not there and not
    as run, and those it named as failed (`AK_FAILED`), whatever its exit. `replayed`, a list on
    the goes after an interrupted first go (`run_done_when`), what those before named as run or
    showed ran failing (`_shown_run`), and empty on each go of a `night`: a test it names as not
    there that it or they named so, or a part of one so named, was there, and a failure it does not
    name as not there and not as run, nor as a part of one so named, or shows ran with them, is one
    (a handed group run failing a part named as not there may have run it), so that go tells nothing
    its tree lacks and is red where it exited 0.
    Every piece gets `times`, the file times recorded as the suite starts (`_record`), in the
    file AK_TIMES names: a record another suite changes meanwhile would cut a later piece's share
    differently.
    With `checked` (`run_done_when`'s) each go of a piece leaves its row where it runs, its first
    go asked for at `asked`, a later one as the go before it ended: a turn it waits for is wait.
    `used`, a dict, gets what a command run as one piece used (`worker.boxed`), and a split
    one's summed direct `cpu_seconds` and whole-box `local_cpu_seconds` for all goes here.
    A red that repeats naming only tests in `known`, failures known before it (the
    target's own red, `land.red_part`), settles nothing: the next one is confirmed too.
    With `blamed` unless asked to `finish_all`, the first red piece's named tests failing alone
    on a waiting piece's turn hold back the rest. If they fail again after all started
    pieces end, none waiting starts and the output names those never started, which leave no
    exit, row or pace.
    `before_replay` is called before each wave of whole pieces going again (`go_again`), including
    a single replay beside the last originals, with the repeated tests that passed alone when one
    piece still wants another whole go in a completed multi-piece landing check (`()` otherwise).
    What it raises ends the suite there; returning truthy with repeated tests keeps that red whole
    result without more whole retries.
    `spare_replay` is asked before the first such wave where confirmed failures leave it
    nothing to decide (`settled_by`), with all their tests: a function
    it answers is called as the wave is omitted, each of its pieces staying red as it first ended.
    `owed`, a function, gives {each test the tree owes an answer: its seconds, None on no record}.  With it,
    pieces red only by tests that passed run alone, every other having passed, do not go whole again once one
    more go passes all of those that no piece has, whole files of the red ones among them (`unpassed`).  They
    stay red: a failure can need the tests that ran before it, and no whole go of theirs passed.
    `helper_free` is called at most once, as a helper's place that passed its pieces ends with
    none waiting, another piece still out and none known red: optional work may use the room.
    Only a stop it raises counts.
    `clean_start`, a list, gets with `shard` and `only` the byte of `activity` this go's own output
    starts at, where it exited 0 naming those tests cleanly (`suite_times.selected_ran`) and none as
    failed, flaky or not there.
    """
    def observed(share, code, killed):
        if raw is not None and (code != SUITE_BUSY or killed):
            raw.setdefault(share, []).append(None if killed else code)

    def outcome(result, failed, stream, start=None):
        """Only raw retains a zero exit contradicted by the runner's failure list."""
        code, text, killed = result
        if code != 0 or killed:
            return result
        code, text = _failure_report(failed, stream, start, text)
        return code, text, False

    if commit:
        from . import prompts
        prepare, remote_commit = {"first": prompts.at_commit(commit)}, {"commit": commit}
    else:
        prepare, remote_commit = {}, {}
    env = suite_env(git_env)
    publish = check_activity.on_child.get()    # the piece pool does not inherit the check
    split = shard is None and names_shard(command)
    if publish and not split:
        kwargs["on_child"] = publish.bind(retry=retrying)
    elif snapshot and not split:
        prepare["reporting"] = functools.partial(
            check_activity.worker_box, run_dir, snapshot, retrying, concurrent=concurrent)
    if shard is not None:
        label, share = go_label(shard, only, chosen), shard if only is None else "1/1"
        if log is not None:
            log(f"AK_SHARD={label} runs here: command is not sent to the suite helper "
                "(pinned piece)")
        output.write(f"--- AK_SHARD={label} ---\n".encode())
        output.flush()
        ran, begun, gone = (None, None, None) if only is None else ([], [], [])
        failed = []
        start, stops, timeout = output.tell(), [], kwargs.pop("on_timeout", None)

        def stopped(why, pid):
            stops.append(why)
            if timeout is not None:
                timeout(why, pid)

        result = worker.boxed(
            ["bash", "-c", command], limit, cwd=str(cwd), activity=activity, output=output,
            env={**env, "AK_SHARD": share}, times=times, only=only, ran=ran, failed=failed,
            started=begun, absent=gone, flaky=flaky, used=used, on_timeout=stopped,
            **prepare, **kwargs)
        observed(shard, result[0], result[2])
        code, text, killed = outcome(result, failed if only is None else [], output, start)
        both = only is not None and not killed and code == 0 and _selection_failures(
            only, ran, failed, gone, chosen=chosen is not None)
        if both:
            output.write(f"[shown run (AK_RAN) and named as failed (AK_FAILED): {' '.join(both)}]\n"
                         .encode("utf-8", "surrogateescape"))
            code = 1
        clash = replayed is not None and [test for test in gone if any(
            _in_tests(name, [test]) for name in replayed + ran)]
        if clash:
            output.write(f"[named as not there (AK_NOT_THERE) though run (AK_RAN): "
                         f"{' '.join(clash)}]\n".encode("utf-8", "surrogateescape"))
            code = code or 1
            if clashed is not None:
                clashed.extend(clash)
        lost = gone and [test for test in gone if test not in ran]
        live = replayed is not None and [test for test in failed if not _in_tests(
            test, lost)] + _shown_run(only, replayed + ran, failed)
        if live and not code:
            output.write(f"[named as failed (AK_FAILED): {' '.join(dict.fromkeys(live))}]\n"
                         .encode("utf-8", "surrogateescape"))
            code = 1
        if only is not None:
            if stops == ["silence"]:
                confirmed[shard] = unfinished(ran, activity, failed, start, only=only, started=begun)
            else:
                confirmed[shard] = [test for test in only if code and ran_to_end(code)
                                    and not killed and test in ran and test in failed]
        if absent is not None and only is not None:
            # the last go's, as a re-run decides
            absent[:] = ([test for test in only if test in gone] if not killed and not both
                         and not clash and not live
                         and passes_what_it_holds(code, only, ran, failed, gone) else [])
        if lacked is not None and only is not None:
            lacked[:] = [test for test in only if test in gone and test not in ran]
        if seen is not None and ran is not None:
            seen[:] = ran
        if missing is not None and gone is not None:
            missing[:] = lost
        if failures is not None:
            failures[:] = failed
        if named is not None and code > 0:
            named.extend(failed)
        if ran is not None:
            code = unnamed(code, only, ran, output)
            if (clean_start is not None and code == 0 and not killed
                    and suite_times.selected_ran(only, ran) and not (failed or gone or flaky)):
                clean_start.append(start)
        if pieces is not None:
            pieces[shard] = None if killed else code
        return code, text, killed
    if not split:
        if log is not None:
            why = "requires AK_SHARD unset" if isinstance(command, Unsharded) else "does not name AK_SHARD"
            log(f"check runs here: command is not sent to the suite helper ({why})")
        path, _, planned = suite_cost(command, cwd, run_dir) if measure else (None,) * 3
        measured = _SuiteMeasure(run_dir) if measure else None
        aborting = kwargs.pop("abort", None)
        def abort():
            if measured:
                measured.sample()
            return aborting() if aborting else False
        failed = []
        start = _output_pos(output)
        result = worker.boxed(["bash", "-c", command], limit, cwd=str(cwd), activity=activity,
                              output=output, env=env, times=times, abort=abort,
                              cpu=measured.cpu if measured else None,
                              quiet=measured.quiet if measured else None, failed=failed,
                              flaky=flaky, used=used, **prepare, **kwargs)
        observed("", result[0], result[2])
        code, text, killed = outcome(result, failed, output, start)
        starved = measured and not killed and measured.starved(code, measured.kills)
        if pieces is not None:
            if starved:
                pieces["1/1"] = OUT_OF_MEMORY
            else:
                pieces.pop("1/1", None)    # a retry decides, even after a memory kill
        if failures is not None:
            failures[:] = failed
        confirmed["1/1"] = failed if code and ran_to_end(code) and not killed and not starved else []
        if named is not None and code > 0:
            named.extend(failed)
        if measured and not killed and code != SUITE_BUSY:
            measured.save(path, 1, 1, not code)
            measured.paced(path, 1)
        if measured:
            measured.overflowed(path, planned)
        return code, text, killed
    with gate_turn(run_dir, activity, log, command, cwd, **remote_commit), ExitStack() as files:
        hold = getattr(_GATE_HELD, "hold", None)
        away = getattr(_GATE_HELD, "away", None)
        path, cpu, mem = suite_cost(command, cwd, run_dir)
        there_command, there_files = pinned(command, times)
        reason = getattr(_GATE_HELD, "here", None)
        prepared = getattr(_GATE_HELD, "prepared", None)
        trees = getattr(_GATE_HELD, "trees", None)
        retired = getattr(_GATE_HELD, "retired", None)
        deadline = time.monotonic() + limit

        def turn_here(waiting, probe=False):
            """Only queueing for a turn stops the clock. A later command probes first."""
            nonlocal hold, reason, deadline, env
            if probe:
                hold = _GATE_HELD.hold = _first_turn(command)
                if hold:
                    reason = None
                    return None
            joined, began, probed = None, time.monotonic(), 0.0

            def elsewhere():
                nonlocal joined, reason, probed
                started, said = time.monotonic(), []
                joined, reason = helper.start(
                    cpu, mem, cwd, said.append, there_command, files=there_files, prepared=prepared,
                    trees=trees, useful=None if probe else pieces_left.sendable,
                    retire=retired.append if trees is not None else None, **remote_commit)
                probed += time.monotonic() - started
                for line in said if joined and log else ():
                    log(line)
                return joined or began + probed >= deadline

            if probe:
                if elsewhere():
                    return joined
                if reason and log is not None:  # before its wait, as a leading suite's (gate_turn)
                    log(f"suite runs here: {reason}")
            hold = _GATE_HELD.hold = _GATE_HELD.home(
                command, elsewhere=elsewhere if waiting else None, keep_log=True)
            queued = max(0.0, time.monotonic() - began - probed)
            deadline += queued
            if on_wait is not None:
                on_wait(queued)
            env = suite_env(git_env)
            return joined

        first = getattr(_GATE_HELD, "first", None)
        if away or first is not None:
            files.callback(release_turn)    # each command gives back its own turns
        if first is not None:
            _GATE_HELD.first = ()
            # An unused preparation reserves CPUs against the next probe.
            if first != (command, (cpu, mem)) or (
                    trees and away.alias not in helper._takers("tests")):
                if first and trees:
                    helper.finish(trees.pop(away.alias))
                release_turn()
                away = turn_here(True, probe=True)
        if hold:
            hold.suite((cpu, mem))
        # Twice the places it starts with, so a faster machine takes more and every place ends
        # near the others; without a turn every piece runs at once.  The helper's count as many
        # as it fits empty: a suite starting on its little room grows into what frees there.
        places = (hold.pieces if hold else 0) + (away.most if away else 0)
        count = 2 * places or derived_heavy_limit(running=0, job_cpus=cpu, job_mem_mb=mem,
                                                  unit=True)
        split_id = secrets.token_hex(12)    # even a retry on the same commit is a new split
        # Each piece here waits for a turn of its own: while none joins or stands idle
        # (`_GateHold.uneven`), its turns are its pieces at once.
        at_once = len(hold.slots) if hold else count
        # the piece threads do not inherit this thread's held turn
        env = suite_env(git_env)
        cancel, writing = threading.Event(), threading.Lock()
        last_shard = None
        printed = []    # (go, test) of each pass, in the live log's order
        measure = _SuiteMeasure(run_dir)
        timeout = kwargs.pop("on_timeout", None)
        silence = kwargs.pop("silence", None)
        silenced = set()    # the pieces whose first go silence stopped, each to go again
        starved = set()     # those whose last go here the kernel killed for memory
        aborted = set()     # stopped by a sibling, with no answer of its own
        interrupted = set() # pieces with any killed or non-runner-ended attempt
        full_landing = _whole_check(checked, "landing", blamed, chosen, shard, only, known)
        whole_tip = _whole_check(checked, "tip", blamed, chosen, shard, only, known)
        asked_at = {}       # by piece, when its last go ended: its next one is owed from then
        home_reason = reason or (
            "no place is left on the suite helper" if away else "a turn here was free first")
        home_reasons = {}
        parcels = getattr(_GATE_HELD, "parcels", None)
        if parcels is None:
            parcels = {}
        # Sampling again for the split spends the helper's deadline.
        joining = 0
        if bool(away) != bool(hold) and (look := getattr(_GATE_HELD, "seen", None)):
            readings, memory, running, more = look
            rest = _at_rest(readings, memory, cpu, mem, rejoining=True)
            pairs = _long_pairs(path, cpu)    # a long suite can cover turns that free as it runs
            if away:
                joining = 2 * min(rest, max(1, running + more(cpu, mem), pairs - away.most))
            else:
                count = max(count, 2 * min(rest, pairs))

        checkout = gitcall.integration.get()
        with ThreadPoolExecutor(max_workers=2 * (count + joining) + 1,
                                initializer=gitcall.integration.set, initargs=(checkout,)) as pool, ExitStack() as done:
            done.callback(cancel.set)    # a guard raising must also drain a running replay
            early = replay = retries = None
            failed_alone, passed_alone = Counter(), {}    # test -> log of its pass
            starts, helper_starts, first_shards = 0, 0, set()
            executed = set()
            # a go ended no plain way or named a flake not in `flaked`, or a piece went whole again
            doubtful = False
            flaked = set()    # files a whole tip's first goes named as flaky and as run
            can_account = whole_tip or full_landing

            def over():
                return run_record.stop_check(run_dir) or cancel.is_set() or (
                    time.monotonic() >= deadline)

            def note_attempt(shard, only, tests, unclear):
                with writing:
                    split_attempts.append(None if unclear else (shard, bool(only), set(tests)))

            def helper_reports(there, shard, code, killed):
                if code in (*helper.GONE, helper.FULL) or killed and flaky is None:
                    return {}
                keys = ("failed", "flaky") if split_attempts is None and not whole_tip else (
                    "ran", "failed", "flaky", "absent")
                reports = helper.report_names(there, shard, keys)
                if flaky is not None:
                    flaky.extend(reports["flaky"] or [])
                return reports

            @contextmanager
            def reporting(piece, shard, there):
                place, retry = there and there.alias, shard in executed
                callbacks = {}
                with ExitStack() as opened:
                    with check_activity._optional():
                        if publish:
                            callbacks["on_child"] = publish.bind(piece, place, retry=retry)
                            if there:
                                callbacks["on_wait"] = publish.wait(piece)
                        elif snapshot and there:
                            callbacks["on_child"], callbacks["on_wait"] = opened.enter_context(
                                check_activity.worker_command(run_dir, snapshot, place, wait=True, retry=retry))
                        elif snapshot:
                            callbacks["reporting"] = functools.partial(
                                check_activity.worker_box, run_dir, snapshot, retry)
                    if snapshot and there and not publish:
                        run_record.stop_check(run_dir)
                    yield callbacks

            def attempt(shard, only=None, first=False, there=None, turn=None, why=None,
                        speculative=False, wavers=True):
                """The piece of `shard`, or with `only` just those of its tests, as one share,
                on the helper's `there` or on this host's `turn` (one taken when None), here for
                `why` where its place gave one; a `first` go stopped for silence goes again, and
                any go silence stops names as its failed tests what it had not ended
                (`unfinished`).  Without `wavers`, passing `only` shows none of them flaky."""
                nonlocal starts, helper_starts, doubtful, can_account
                run_record.stop_check(run_dir)
                with writing:
                    starts += 1
                    if there is not None:
                        helper_starts += 1
                    elif first and only is None and not speculative:
                        first_shards.add(shard)
                handle, piece = tempfile.mkstemp(
                    dir=activity.parent, prefix=f"{activity.stem}-piece-", suffix=".log")
                os.close(handle)    # kept to the suite's end by name: open, each took a descriptor
                piece = Path(piece)
                files.callback(piece.unlink)
                label = go_label(shard, only)
                header = f"--- AK_SHARD={label} ---\n".encode()

                class Output:
                    def __init__(self):
                        self.pending, self.log, self.kept = b"", piece.open("wb"), {}

                    def emit(self, data):
                        nonlocal last_shard
                        output.write((header if last_shard != label else b"") + data)
                        output.flush()
                        last_shard = label
                        if timed is not None:
                            printed.extend((self, test) for test in suite_times.reported(data))

                    def write(self, data):
                        with writing:
                            self.log.write(data)
                            self.log.flush()
                            # A sibling can take the live log only between whole lines.
                            self.pending += data
                            lines, newline, self.pending = self.pending.rpartition(b"\n")
                            if newline:
                                self.emit(lines + newline)

                    def flush(self):
                        self.log.flush()

                    def finish(self):
                        with writing, self.log:
                            if self.pending:
                                self.emit(self.pending + b"\n")
                                self.pending = b""

                stops = []

                def stopped(why, pid):
                    stops.append(why)
                    if speculative and why == "silence":
                        return    # this discarded go cannot explain a later suite stop
                    if why == "abort":
                        aborted.add(piece)
                    elif why == "silence" and first:
                        silenced.add(shard)     # its siblings run on; it goes again after them
                    else:
                        if why != "silence":
                            cancel.set()        # the ceiling is every piece's; a hang below
                        if timeout is not None:
                            timeout(why, pid)

                def abort():
                    measure.sample()
                    return cancel.is_set()

                local = None if there or turn else hold
                turn = turn or (local.take(over) if local else True)
                # The watchdog reads this piece's file, so a chatty sibling cannot hide silence.
                left = deadline - time.monotonic()
                if turn is None or left <= 0 or cancel.is_set():
                    if local:
                        local.give(turn)
                    if cancel.is_set():
                        aborted.add(piece)
                    cancel.set()
                    if split_attempts is not None:
                        note_attempt(shard, only, (), True)
                    return worker.TIMEOUT, piece, True, [], []
                if log is not None:
                    reason = home_reasons.get(shard) or why or (home_reason if first else
                        "command is not sent to the suite helper (piece retry)")
                    with writing:
                        log(f"AK_SHARD={label} on {machines.label(there.alias)}" if there else
                            f"AK_SHARD={label} runs here: {reason}")
                stream, tests, ran = Output(), [], []
                begun = [] if only is not None else None
                track_flakes = bool(only) or flaky is not None
                reported = [] if track_flakes or split_attempts is not None else None
                own = {**env, "AK_SHARD": shard if only is None else "1/1"}
                if own.get(worker.RUN_MARKER):
                    # A stop ends this piece's own processes, never a sibling's that runs on.
                    own[worker.RUN_MARKER] += f"/piece-{shard.replace('/', '-')}"
                try:
                    kills = measure.oom("oom_kill")
                    with reporting(piece, shard, there) as callbacks, history.check(
                            checked, f"AK_SHARD={shard} {command}", asked_at.get(shard, asked),
                            there and there.alias, narrow=only is not None) as ended:
                        here = {} if there else {"cpu": measure.cpu, "quiet": measure.quiet,
                                                 "times": times, "only": only, "failed": tests,
                                                 "ran": ran, "started": begun, "flaky": reported,
                                                 "used": ended, **prepare}
                        code, killed = None, False
                        try:
                            code, _, killed = (worker.limited if there else worker.boxed)(
                                helper.piece(there, shard, there_command)
                                if there else ["bash", "-c", command],
                                left, cwd=str(cwd), activity=piece, output=stream,
                                env=own, abort=abort,
                                on_timeout=stopped, silence=silence if first else later or silence,
                                **here, **callbacks, **kwargs)
                        except (OSError, subprocess.SubprocessError):
                            if not speculative:
                                raise
                        finally:
                            with check_activity._optional():
                                # A lost piece ran, even with first-go limits again. A refusal didn't.
                                refused = code in (None, SUITE_BUSY) or there and code == helper.FULL
                                if killed or not refused:
                                    executed.add(shard)
                                if publish:
                                    publish.finished(piece)
                            if reported and flaky is not None and not (speculative and only):
                                flaky.extend(reported)
                            # Only FULL guarantees no box could replace a previous receipt.
                            if there and (killed or code != helper.FULL):
                                with writing:
                                    shards = parcels.setdefault((there.alias, there.key), {})
                                    shards[shard] = (None if shard in shards else ended, there.memory_mb)
                        raw_code, failed = code, tests
                        reports = {"ran": ran, "flaky": reported}
                        if there:
                            reports = helper_reports(there, shard, code, killed)
                            failed = reports.get("failed")
                            if not killed and ran_to_end(code):
                                tests.extend(failed or [])
                        code, _, killed = outcome((code, "", killed), failed, stream)
                        ended.update(exit=None if killed else code, repository_id=project,
                                     split_id=split_id)
                        if there and prepared and ended["exit"] == 0:
                            ended["prepare_seconds"] = prepared.pop(there.key, None)
                        if (whole_tip and speculative and only and not there and not stops
                                and not reported and type(code) is int and code != 0
                                and not _attempt_unclear(code, killed, tests, only, ran)[1]):
                            ended["early_failures"] = list(tests)
                    # Where its failed names cannot be read, any time it printed may be a failure's.
                    if timed is not None and failed is not None:
                        stream.kept = _without_failed_times(
                            suite_times.reported(piece), failed, only)
                    with writing:   # its siblings' threads add theirs
                        if used is not None and not there:
                            used["cpu_seconds"] = (used.get("cpu_seconds", 0)
                                                   + (ended.get("cpu_seconds") or 0))
                            used["local_cpu_seconds"] = (used.get("local_cpu_seconds", 0)
                                                         + _local_cpu(ended))
                    # The early whole go may have lacked what its siblings used. Keep its
                    # check row but leave the ordinary replay due, without stopping them.
                    if speculative and only is None and (stops == ["silence"]
                            or not killed and measure.starved(code, kills)):
                        if track_flakes and reported:
                            doubtful = True
                        if split_attempts is not None:
                            note_attempt(shard, only, tests, True)
                        return None
                    if not speculative and stops == ["silence"]:
                        tests[:] = unfinished(ran, piece, tests, only=only, started=begun)
                        if not first and not tests:
                            # Naming no test it had not ended, the suite is red whole
                            # (`land.red_part`): what its siblings end in changes nothing.
                            cancel.set()
                    if not there or raw_code not in (*helper.GONE, helper.FULL):
                        observed(shard, raw_code, killed)
                        if killed or code != SUITE_BUSY and not ran_to_end(code):
                            with writing:
                                interrupted.add(shard)
                    bad_failed, unclear = _attempt_unclear(code, killed, tests, only, ran)
                    if split_attempts is not None and there and (killed or code != helper.FULL):
                        if killed or code in helper.GONE or over():
                            note_attempt(shard, only, tests, True)
                        elif code != SUITE_BUSY or any(names != [] for names in reports.values()):
                            note_attempt(shard, only, tests, unclear or None in reports.values())
                    elif split_attempts is not None and not there and (
                            killed or code != SUITE_BUSY or ran or tests or reported):
                        note_attempt(shard, only, tests, unclear)
                    if raw_code != code:    # AK_FAILED contradicted a zero exit
                        can_account = False
                    if bad_failed:
                        doubtful = True
                    # A test its own runner saw fail, then pass, may be any piece's: no plain end,
                    # but for a file a tip's first go also ran, which `settled_by` compares.
                    if track_flakes and reports.get("flaky", []) != []:    # unread, it may name some
                        named = (_flaked_files(reports["flaky"], reports["ran"])
                                 if whole_tip and first and None not in reports.values() else None)
                        if named is None:
                            doubtful = True
                        else:
                            flaked.update(named)
                    if unclear and (killed or not there or code not in (*helper.GONE, helper.FULL)):
                        doubtful = True
                    discard = speculative and (
                        unclear if only else not killed and not over()
                        and code != SUITE_BUSY and not ran_to_end(code))
                    if speculative:
                        if code == SUITE_BUSY and not killed:
                            return code, piece, killed, tests, ran    # goes gives back the hold
                        if flaky is not None and only and not discard:
                            flaky.extend(reported)
                    elif not there and not killed and measure.starved(code, kills):
                        starved.add(shard)
                    else:
                        starved.discard(shard)
                    # A partial repeat still proves passes for the tests it ran, even
                    # when it cannot confirm failures and the ordinary repeat is due.
                    if only and not killed and ran_to_end(code):
                        # A failed file blocks inferring a case's pass from AK_RAN,
                        # but AK_FLAKY can name that pass explicitly.
                        candidates = reported if code and not tests else ran + reported
                        passes = {test: piece for test in candidates if _in_tests(test, only)
                                  and (test in reported or not _in_tests(test, tests))
                                  and not any(_in_tests(failed, [test]) for failed in tests)}
                        with writing:
                            if code and not discard:
                                failed_alone.update(tests)
                            passed_alone.update(passes)
                            if flaky is not None:
                                flaky.extend(test for test in [*(only if wavers else ()), *failed_alone, *reported]
                                             if test not in flaky and _in_tests(test, passed_alone))
                    if discard:
                        return None
                except BaseException:
                    cancel.set()    # its siblings stop rather than wait out the limit for it
                    raise
                finally:
                    stream.finish()
                    asked_at[shard] = time.time()
                    if local:
                        local.give(turn)
                return code, piece, killed, tests, ran

            def retryable(tests):
                # Keep malformed failures unresolved instead of dropping them or putting bad bytes in AK_ONLY.
                return tests if tests and all(suite_times.runner_path(t) for t in tests) else []

            def steady(tests):
                passed = tuple(passed_alone)    # sibling retries can add passes
                return [test for test in tests if not _in_tests(test, passed)]

            def stands(result):
                code, _, killed, tests, _ = result
                return bool(code and ran_to_end(code) and not killed
                            and set(retryable(steady(tests))) - set(known))

            def run_alone(shard, only):
                # A runner may stop on a different test each time. Allow one repeat per
                # requested name, never one per name it invents (e.g. a temporary path).
                for go in range(len(only) + 1):
                    code, piece, killed, tests, ran = result = attempt(shard, only, turn=True)
                    if not code or killed or not ran_to_end(code):
                        return result
                    new = [test for test in steady(tests) if test not in known]
                    twice = [test for test in new if failed_alone[test] >= 2]
                    if twice == new and (tests or go):
                        return result
                return code, piece, killed, twice, ran

            def attempts(which):
                """Run the whole pieces at `which` on this host's turns as its first pieces ran
                (`_Pieces`): once none waits to start, a turn one ends on goes back to the host."""
                nonlocal doubtful
                doubtful = True
                left, futures = retries or _Pieces(which), []
                if retries is not None:
                    left.waiting = list(which)
                left.hold = hold

                def place():
                    if taken := left.next(over, None):
                        index, turn, _ = taken
                        try:
                            futures.append(pool.submit(place))
                            results[index] = attempt(f"{index + 1}/{count}", turn=turn)
                        finally:    # one that raised too, or a sibling waits for it
                            left.done(index, False, turn, None)

                try:
                    futures.append(pool.submit(place))
                    for future in futures:
                        future.result()
                except BaseException:
                    cancel.set()
                    raise
                for index in left.waiting:    # stopped before it ran
                    results[index] = attempt(f"{index + 1}/{count}")

            @functools.cache
            def pace():
                return history.suite_pace(project, command, count)

            def useful(alias):
                return pieces_left.useful(alias, *pace())   # read history with the queue free

            def pull(here):
                """This host, where `here`, and `away`'s VMs each take the next waiting piece
                as a place frees; while one waits, the helper is asked again each GATE_POLL (`ask`),
                also while the suite runs VMs there, which its probe counts, and those it gives
                take the waiting pieces.  Without `here`, while a piece has waited a poll for a
                place, the suite waits for a turn here too, as any suite does."""
                nonlocal hold, env, early
                pieces_left.hold, futures = hold, []

                def stops_all(go):    # one raising stops its siblings, else awaited before it
                    @functools.wraps(go)
                    def run(*args):
                        try:
                            return go(*args)
                        except BaseException:
                            cancel.set()
                            raise
                    return run

                def unavailable():
                    # Behind the merge only a helper that took part counts, not one configured.
                    return (over() or measure.short() or away or helper_starts or pieces_left.there
                            or full_landing and helper._takers("tests"))

                def fresh(index=None):
                    nonlocal early, replay, retries
                    if (not (full_landing or whole_tip) or not hold
                            or len(first_shards) != count or unavailable()
                            or not (turn := pieces_left.retry(index, over))):
                        return
                    shard = f"{pieces_left.early + 1}/{count}"
                    try:
                        with pieces_left.cond:    # published before the last original leaves
                            if not pieces_left.out:
                                return
                            if index is None:
                                retries = _Pieces([])
                                retries.hold = hold
                                replay = pool.submit(repeat, shard, None, turn, True)
                            else:
                                early = pool.submit(repeat, shard, results[index][3], turn, True)
                            turn = None
                    finally:
                        if turn is not None:
                            pieces_left.give(turn)

                @stops_all
                def repeat(shard, tests, turn, late=False):
                    # A test may fail only under the load of the other pieces.
                    def settles():
                        return (blamed and result and stands(result)
                                and not measure.short() and not cancel.is_set())
                    try:
                        if tests is None:
                            if before_replay is not None:
                                before_replay(())
                            if not _piece_fits(cpu, mem, hold.landing_since):
                                return None
                        if late and (unavailable() or pieces_left.stopped or not pieces_left.out):
                            return None
                        result = attempt(shard, tests, turn=turn, speculative=True)
                        if tests is None:
                            return result
                        if result and not result[0]:
                            with pieces_left.cond:
                                pieces_left.green = True
                        pieces_left.hold_back(settles())
                    finally:
                        if tests is not None:
                            pieces_left.clear_pause()
                        (pieces_left if tests else retries).give(turn)
                    if pieces_left.green:
                        fresh()
                    if pieces_left.held:
                        with pieces_left.cond:
                            while pieces_left.out and not over():
                                pieces_left.cond.wait(GATE_POLL)
                        result = run_alone(shard, tests)
                        if settles() and pieces_left.waiting:
                            confirmed[shard] = steady(result[3])
                            pieces_left.stop()
                        pieces_left.hold_back(False)
                        return result
                    return None if result and stands(result) else result

                @stops_all
                def place(there=None):
                    """A VM there takes piece after piece, to the one it gives back.  Here one place
                    at a time waits for a piece and its turn, and once it has them the next waits:
                    a thread for each waiting piece grew with the cut, not with the turns."""
                    nonlocal early, helper_free
                    stays, alias, result = True, there and there.alias, None
                    while stays and (taken := pieces_left.next(over, alias)) is not None:
                        (index, turn, full), shard = taken, f"{taken[0] + 1}/{count}"
                        if index == pieces_left.early:
                            early = pool.submit(repeat, shard, results[index][3], turn)
                            continue
                        back = reserve = False
                        try:
                            if not there:
                                futures.append(pool.submit(place))
                            request = there and helper.piece_request(there)
                            result = attempt(shard, first=True, there=request, turn=turn,
                                             why=full and "every place on the suite helper is taken")
                            code, _, killed, tests, _ = result
                            if there and code in (*helper.GONE, helper.FULL) and not killed:
                                back = code
                            else:
                                results[index], where[index] = result, there
                                reserve = (not finish_all and (hold or there) and code and ran_to_end(code)
                                           and not killed and bool(set(retryable(tests)) - set(known)))
                        finally:
                            pieces_left.done(index, back, turn, alias, reserve)
                        if pieces_left.green:
                            fresh()
                        elif reserve and pieces_left.early is None:
                            fresh(index)
                        if there and back == helper.BROKEN and trees is not None:
                            with pieces_left.cond:
                                if (stale := trees.get(there.alias)) and stale.key == there.key:
                                    retired.append(trees.pop(there.alias))
                        if there and code and log is not None:
                            home_reasons[shard] = f"helper {machines.label(there.alias)} {helper.failure(code)}"
                        if back == helper.SHORT and (least := helper.short(request)) and log:
                            log(f"the suite helper's VMs of {request.memory_mb} MiB ran out of "
                                f"memory: its next VMs get {least} MiB")
                        elif back == helper.LOST and log:
                            # Without this a suite the helper lost reads as one it ran.
                            log(f"the suite helper {machines.label(there.alias)} lost AK_SHARD={shard}; " + (
                                "it starts no more, the check being red" if pieces_left.stopped else
                                "it runs again on the first machine with room, this one included"))
                        stays = there and not back
                    if not (there and stays and result):
                        return
                    with pieces_left.cond:
                        if (not helper_free or pieces_left.waiting or not pieces_left.out or over()
                                or any(went and (went[0] or went[2]) for went in results)):
                            return
                        offer, helper_free = helper_free, None
                    try:
                        offer()
                    except (gitcall.Stopped, run_record.StopRequested):
                        raise
                    except Exception:
                        pass

                def ended():    # no piece waits or runs, or no place is left to take one
                    return over() or not (pieces_left.waiting or pieces_left.out) or not (
                        here or pieces_left.there)

                blocked = check_activity.Placement(publish)

                def until(seconds):    # a turn here is wanted while a piece waits
                    def enough():
                        done = ended() or not pieces_left.mine(None)
                        blocked(not done)
                        return done

                    with pieces_left.cond:
                        return pieces_left.cond.wait_for(enough, seconds)

                def waited():    # True once a piece waited a poll, False once none may come
                    with pieces_left.cond:
                        while not ended():
                            if not until(GATE_POLL):
                                return True
                            pieces_left.cond.wait_for(
                                lambda: ended() or pieces_left.mine(None), GATE_POLL)
                    return False

                @stops_all
                def ask():
                    asked = time.monotonic()    # as the suite went
                    while True:
                        with pieces_left.cond:
                            if ended():
                                return
                            # A place ending wakes this, yet it asks once a poll at most.
                            left = asked + GATE_POLL - time.monotonic()
                            pieces_left.cond.wait(left if left > 0 else GATE_POLL)
                            if ended() or pieces_left.held or not pieces_left.sendable() or (
                                    time.monotonic() < asked + GATE_POLL):
                                continue
                        asked = time.monotonic()
                        said, answer = [], []
                        # The suite never waits on an answer (a probe, a copy sent) past its
                        # last piece: one that comes later finishes the helper it joined.
                        threading.Thread(target=start, args=(said, answer), daemon=True,
                                         name=ASKING).start()
                        with pieces_left.cond:
                            while not answer and not ended():
                                pieces_left.cond.wait(GATE_POLL)
                            answer.append(None)
                        if joined := answer[0]:
                            for line in said if log else ():
                                log(line)
                            run_there(joined)

                def start(said, answer):
                    gitcall.integration.set(checkout)
                    # A late answer may outlive the list. Only an accepted offer can
                    # replace one of its trees, which a sibling may still be using.
                    with pieces_left.cond:
                        previous = (trees or {}).copy()
                    joined = helper.start(cpu, mem, cwd, said.append, there_command,
                                          files=there_files, prepared=prepared, useful=useful,
                                          trees=previous.copy(), retire=lambda _: None,
                                          **remote_commit)[0]
                    old = joined and previous.get(joined.alias)
                    fresh = joined and (not old or old.key != joined.key)
                    with pieces_left.cond:
                        if not answer and joined and pieces_left.sendable(joined.alias):
                            if trees is None:
                                files.callback(_finish_suite, joined, parcels)
                            elif fresh:
                                if old and trees.get(joined.alias) is old:
                                    retired.append(old)
                                trees[joined.alias] = joined
                            elif trees.get(joined.alias) is not old:
                                joined = None    # a sibling reported it broken
                            answer.append(joined)
                        else:
                            answer.append(None)
                        pieces_left.cond.notify_all()
                    if fresh and not answer[0]:
                        helper.finish(joined)

                def run_there(there):
                    with pieces_left.cond:
                        vms = min(there.count, len(pieces_left.sendable(there.alias)))
                        pieces_left.there += vms
                        pieces_left.pause_early = None
                        if pieces_left.pausing:
                            pieces_left.pausing = False
                            pieces_left.cond.notify_all()
                    futures.extend(pool.submit(place, there) for _ in range(vms))

                if here:
                    futures.append(pool.submit(place))
                if away:
                    run_there(away)
                # Also for a suite with a turn free here at once: until 25 Dec 2026 it never asked,
                # and 443 of 561 landing checks of 14 days ran here alone, nearly all with pieces
                # waiting, the other machine idle two thirds of that time.
                futures.append(pool.submit(ask))
                try:
                    while not (here or hold) and waited():
                        # Pieces there write the gate log meanwhile: the wait leaves it be.
                        hold = _GATE_HELD.hold = _GATE_HELD.home(
                            command, path=Path(os.devnull), until=until)
                        if hold:    # a turn joining mid-pass (`_GateHold.uneven`)
                            hold.uneven, pieces_left.hold, env, here = (
                                True, hold, suite_env(git_env), True)
                            pieces_left.spare()    # its last may have started there meanwhile
                            futures.append(pool.submit(place))
                    blocked(False)
                    for future in futures:
                        future.result()
                except BaseException:
                    cancel.set()
                    raise
                if early is None and pieces_left.early in pieces_left.waiting:
                    # No turn came free for its repeat: due now, on none, while pieces wait on it,
                    # else in its order among the red ones, below.
                    pieces_left.waiting.remove(pieces_left.early)
                    if pieces_left.waiting:
                        early = pool.submit(repeat, f"{pieces_left.early + 1}/{count}",
                                            results[pieces_left.early][3], True)
                        early.result()    # no piece starts before it decided
                    else:
                        pieces_left.early = None

            home = _home_tests()
            count += joining if home else 0
            results, where, pieces_left = [None] * count, [None] * count, _Pieces(
                range(count), defer=not home)
            pieces_left.pause_early = (
                (lambda: not measure.short())
                if blamed and not chosen and not only and not away else None)
            pull(hold or not away)    # the hold's turns decide how many run here at once
            # Those on the helper held none of this host's memory, nor needed its CPU.
            ran = [result for result, there in zip(results, where) if result and not there]
            if ran and not any(
                    result[2] or result[0] == SUITE_BUSY for result in results if result):
                measure.save(path, len(ran), None if hold and hold.uneven else
                             min(len(ran), at_once),
                             not any(result[0] for result in results if result))
            named = {}    # by index, a piece red on a machine naming tests: its result there
            if any(where) and log is not None and not pieces_left.lost and all(
                    result and not result[0] and not result[2] for result in results):
                log(f"every piece passed on the suite helper {machines.label(next(filter(None, where)).alias)}"
                    f"{' and this host' if not all(where) else ''}")
            again, retried = [], set()
            settled = False
            turned = False    # a wait for a turn here is over, none taken where turns are off

            def wait_busy():
                nonlocal hold, deadline, env
                if early is not None:
                    early.result()    # busy_turn releases even the turn the repeat runs on
                if replay is not None:
                    wait([replay])    # only goes consumes its answer
                    if cancel.is_set():
                        return
                queued = busy_turn(run_dir, activity, log, command, cwd)
                deadline += queued
                if on_wait is not None:
                    on_wait(queued)
                hold = getattr(_GATE_HELD, "hold", None)
                if hold is not None:
                    hold.alone()
                env = suite_env(git_env)

            # What a machine failed or stopped runs again here, a stopped piece alone, below; what
            # it lost or had no room for, on the first machine with room, this one included. The
            # tests a red piece named go first, but for one early repeat (`pull`) once no piece
            # waits, one piece at a time, taking no turn: they cost what a model's own test does,
            # which takes none, where a turn was over an hour away (30 Oct 2026). One confirmed red
            # settles the suite; later named reds keep their helper output. Whatever then runs
            # whole here waits for this host's turns.
            while not cancel.is_set():
                if pieces_left.waiting and (hold or turned):
                    pull(True)
                for index, there in enumerate(where):
                    if index in again or not there or not results[index][0] or results[index][2]:
                        continue
                    again.append(index)
                    if log is not None:
                        # its go here takes its place in the suite's output: a copy keeps this one
                        handle, kept = tempfile.mkstemp(dir=run_dir or activity.parent,
                                                        prefix=f"{activity.stem}-helper-failed-",
                                                        suffix=".log")
                        os.close(handle)
                        shutil.copyfile(results[index][1], kept)
                        log(f"WARN AK_SHARD={index + 1}/{count} failed on the suite helper; "
                            f"what it printed there: {kept}")
                    if ran_to_end(results[index][0]) and retryable(results[index][3]):
                        named[index] = results[index]
                for index in sorted(set(named) - retried,
                                    key=lambda index: (index != pieces_left.early, index)):
                    if settled or pieces_left.waiting or (
                            pieces_left.stopped and index != pieces_left.early):
                        break
                    retried.add(index)
                    shard, result = f"{index + 1}/{count}", None
                    if early and index == pieces_left.early:
                        result, early = early.result(), None
                    while True:
                        results[index] = result or run_alone(shard, named[index][3])
                        code, _, killed, tests, _ = results[index]
                        if code != SUITE_BUSY or killed or cancel.is_set():
                            break
                        result = None
                        wait_busy()
                    if not finish_all and stands(results[index]):
                        settled = True
                if hold or turned or not (
                        set(again) - set(named) or pieces_left.waiting) or over():
                    break
                away = turn_here(pieces_left.waiting)
                turned = not away
                if away:
                    pull(hold)
            if not cancel.is_set() and (whole := [index for index in again if index not in named]):
                attempts(whole)
            for index in pieces_left.waiting:    # stopped before it ran
                if results[index] is None:
                    results[index] = attempt(f"{index + 1}/{count}")
            hold = getattr(_GATE_HELD, "hold", None)
            if hold is not None and replay is None:
                hold.alone()
            chunks, red, flakes, alones = [], [], [], {}
            repeated = {}    # by index, the last red of a piece that already went whole again
            stop_whole = False    # a red whole repeat stopped before more goes (before_replay)
            omitted = {}    # by share, why it left out its whole go (`settled_by`, `unpassed`)
            shortened = set()    # those of them a shorter go stood in for
            paused = {}    # confirmed pieces, until another piece passes their tests alone
            stopped_by = set().union(*confirmed.values())    # never reopen a check with unrun pieces

            def sure():    # a piece's own red is confirmed: the check cannot pass any more
                return any(set(tests) - set(known) for tests in confirmed.values())

            def goes(index):
                """Piece `index`'s goes after its first, as `go_again` runs them: it yields what
                each runs, its named tests or None for the whole piece, and is sent its end.
                It yields its share on confirmation and resumes only if that red goes away."""
                code, piece, killed, tests, ran = results[index]
                original = (results[index] if replay is not None and index == pieces_left.early
                            else None)
                shard = f"{index + 1}/{count}"
                failed = only = alone = passed = hung = None
                how, left = "failed", WHOLE_AGAIN
                if shard in silenced and not cancel.is_set():
                    # stopped at its suite's pace: once more alone, with the rest of the limit
                    failed = piece.read_bytes()
                    how = f"was stopped after {silence / 60:g} min of silence"
                    code, piece, killed, tests, ran = yield None
                elif shard in starved and not cancel.is_set():
                    code, piece, killed, tests, ran = yield None
                if index in named:    # its tests the helper named, run alone here
                    _, there, _, only, _ = named[index]
                    failed = there.read_bytes()
                    how = f"failed on the suite helper {machines.label(where[index].alias)}"
                # a go killed here with no cancel was stopped for silence (`attempt`)
                # Even under cancellation, walk the original and the pass up to their
                # already started replay. Its exit and output still belong to this piece.
                while not cancel.is_set() or (original and replay is not None):
                    if code == SUITE_BUSY:
                        wait_busy()
                    elif shard in starved:
                        break   # the host's red, never a test's (`land.red_part`)
                    elif only is not None:
                        # Failing again alone (ended by its runner, `ran_to_end`), or stopped for
                        # silence again before they ended, the tests the piece named confirm it
                        # red in a fraction of its time; one the shell or a signal ended confirms
                        # nothing; passing, the whole piece decides (or `unpassed`), as a failure can
                        # need the tests that ran before it, and a runner that stops at its first failure
                        # names none of those it never reached.  Red again by tests that passed
                        # alone too, it goes whole again, `WHOLE_AGAIN` times in all, while no
                        # other piece's red is confirmed: 10 of 11 such pieces were red by tests
                        # that failed, then passed, on other trees as well, and the search each
                        # started, by whole checks of 40 minutes, held 47 approved changes for
                        # ten hours (25 Dec 2026).
                        if code and not killed and not ran_to_end(code):
                            break
                        if code and (steady(tests) or not tests):
                            alones[shard] = "its failed tests failed again, run alone"
                            results[index] = code, piece, killed, tests, ran
                            confirmed[shard] = steady(tests)
                            yield shard
                        if hung:
                            # what hung needs what ran before it, and the piece's own goes,
                            # hanging, decided it already
                            code, piece, killed, tests, ran = hung
                            break
                        # A file's pass covers its cases. One case passing cannot
                        # explain the file's failure or supply its comparison log.
                        logs = passed_alone.copy()
                        ran_alone = {test: log for test in only for name, log in logs.items()
                                     if _in_tests(test, [name])}
                        if ran_alone:
                            # passing alone, they failed, then passed, whatever the piece does next
                            reruns = dict.fromkeys(ran_alone.values())
                            flakes.append(flaky_record(f"{command} (AK_SHARD={shard})", failed,
                                                       (path.read_bytes() for path in reruns),
                                                       activity, run_dir, log, how, narrow=True))
                            passed = ran_alone
                        # one it did not run alone may fail there too: no go after the next
                        only, left = None, left - 1 if len(ran_alone) == len(only) else 0
                    elif killed:
                        if not tests:
                            break   # it names no test it had not ended
                        hung, only = (code, piece, killed, tests, ran), tests
                    elif not code:
                        break
                    elif failed is None or (passed and left and retryable(tests)
                                            and ran_to_end(code) and not sure() and not stop_whole):
                        if passed:
                            repeated[index] = code, piece, killed, tests, ran
                        failed = piece.read_bytes()
                        # Only a piece whose runner ended it (`ran_to_end`) may narrow to its
                        # named tests: an interrupted piece never reached what follows them.
                        only = retryable(tests) or None if ran_to_end(code) else None
                    else:
                        break
                    if only and stopped_by and index != pieces_left.early:
                        only = [t for t in only if not _shown_run([t], [t], stopped_by)]
                        if not only:
                            break
                    code, piece, killed, tests, ran = yield only
                # A sibling stopped the suite before this go could answer. Its raw exit
                # stays recorded, but it cannot replace a failure we already have.
                if original and (code is None or cancel.is_set()
                                 and (code == SUITE_BUSY or piece in aborted)):
                    code, piece, killed, tests, ran = repeated.get(index, original)
                    if index not in repeated:
                        passed = None
                if failed is not None and code == 0 and not passed:
                    flakes.append(flaky_record(f"{command} (AK_SHARD={shard})", failed,
                                               [piece.read_bytes()], activity, run_dir, log, how))
                if alone is None and passed and code:
                    alone = _after_passed_alone(
                        passed, tests if not killed and ran_to_end(code) else ())
                results[index] = code, piece, killed, tests, ran
                alones[shard] = alone

            def go_again(which):
                """The goes the pieces at `which` ask for (`goes`), until none asks another: named
                tests side by side (`side_by_side`), then the whole pieces at once, on turns here
                taken as their first ones were (`_GateHold.suite`, `attempts`): a turn kept for
                each from its first go would sit idle while most are settled by their named
                tests."""
                nonlocal replay, doubtful, stop_whole
                going, asked = {index: goes(index) for index in which}, {}
                if can_account and spare_replay:
                    # A confirmation replaces the original result, even if its runner stopped
                    # at the first failure and never reached the other names.
                    first_failed = [test for index in which
                                    for test in named.get(index, results[index])[3]]
                # A repeat still running when the initial pieces end is already one of
                # the named goes. Its siblings can start beside it under the usual rule.
                running = {early: pieces_left.early} if early and pieces_left.early in going else {}

                def settled_by():
                    """The confirmed tests beside which the remaining whole goes decide nothing.
                    A tip check that keeps `split_attempts` may excuse a single red for a repair
                    merged meanwhile (`land._one_confirmed_piece`), which needs the replays.
                    So does a flake, unless two pieces are confirmed and no failure is in its file."""
                    if known or doubtful:
                        return []
                    if unrun and not (full_landing and pieces_left.stopped and stopped_by
                                      and len(confirmed) > 1 and stopped_by.issubset(
                                          confirmed.get(f"{pieces_left.early + 1}/{count}", ()))):
                        return []
                    if blamed and len(confirmed) == 1:
                        tests, = confirmed.values()
                    elif can_account:
                        if (len(confirmed) < (1 if split_attempts is None else 2)
                                or not all(confirmed.values()) or pending
                                or pieces_left.lost or last):
                            return []
                        tests = [test for names in confirmed.values() for test in names]
                        # Counts alone are shared across pieces. Every original failure must
                        # have its own answer, with no file also standing for a case of it.
                        if not suite_times.selected_ran(first_failed, [*tests, *passed_alone]):
                            return []
                        labels = sorted(map(_norm_test_label, first_failed), key=len)
                        if any(_in_tests(test, labels[:i]) for i, test in enumerate(labels)):
                            return []
                        # A flake beside one red, or in a file that may have failed, is no aside.
                        owners = set(map(_test_file, first_failed)) if flaked else set()
                        if flaked and (len(confirmed) < 2 or None in owners
                                       or set(map(_file_key, owners)) & flaked):
                            return []
                    else:
                        return []
                    passed = {test for index in going
                              for test in named.get(index, results[index])[3]}
                    return tests if (
                        tests and set(tests) == set(failed_alone)
                        and min(failed_alone.values()) >= 2 and passed <= set(passed_alone)
                        and not any(_in_tests(test, passed_alone) for test in tests)
                        and not any(_in_tests(test, tests) for test in passed_alone)) else []

                def unpassed(which):
                    """What `owed` still asks where each piece at `which` is red only by tests that passed run
                    alone and every other piece passed: the tests no go passed and all in those red tests'
                    files.  [] where that cannot be told, as after a stop for silence or memory (`last`), or
                    would cost more than a piece, as it can after a runner that stops at its first failure.
                    Beside another red too: a whole replay then leaves passes the next check goes on from."""
                    reds = [repeated.get(index, named.get(index, results[index])) for index in which]
                    failed = [test for *_, tests, _ in reds for test in tests]
                    if owed is None or silenced or starved or steady(failed) or not all(
                            tests and ran_to_end(code) and not killed for code, _, killed, tests, _ in reds
                    ) or any(not result or result[0] for index, result in enumerate(results) if index not in which):
                        return []
                    passed, costs = {}, owed()
                    for go, test in printed:
                        suite_times.add(passed, {test: go.kept.get(test)})
                    passed = suite_times.resolve_labels(passed)
                    again = set(map(_test_file, failed))
                    rest = [test for test in costs if (path := _test_file(test))
                            and (path in again or test not in passed)
                            and suite_times.runner_path(test) and (Path(cwd) / path).is_file()]
                    if not again <= {_test_file(test) for test in rest if costs[test] is not None} or (
                            sum(costs[test] or 0 for test in rest) * count > sum(filter(None, costs.values()))):
                        return []
                    # One new in its file is on no record, and may fail only after the others there.
                    return rest + [test for test in dict.fromkeys(failed) if not _in_tests(test, rest)]

                def omit(which, why):
                    """The pieces at `which` stay red as they ended, their whole replay left out for `why`."""
                    for index in which:
                        del going[index]
                        results[index] = named.get(index, results[index])
                        omitted[f"{index + 1}/{count}"] = (
                            f"its failed tests passed run alone{why}\n"
                            "what it printed: the failed output its flaky record below names")

                def answer(index, ended=None):
                    try:
                        asked[index] = going[index].send(ended)
                        if isinstance(asked[index], str):
                            paused[asked[index]] = index, going.pop(index)
                    except StopIteration:
                        del going[index]

                def side_by_side():
                    """Each piece's named tests, go after go, until it asks for its whole piece or
                    ends, taking no turn, as those named on the helper (above).  So a go starts
                    beside its siblings' only while the host's cores, less the threads that want
                    one now, fit one more piece (`host.cpu_room`), as a piece's turn does: one go
                    looks at a time, the next once it has started, and one finding no room looks
                    again after a poll or a sibling's end.  Beside none a go starts without a
                    look; where the host shows no such count, one after another."""
                    blocked = check_activity.Placement(publish)
                    try:
                        while True:
                            ready = [index for index in sorted(going)
                                     if asked[index] is not None
                                     and index not in running.values()]
                            active = set(running)
                            if ready and replay is not None and not replay.done():
                                active.add(replay)
                            if ready and (not active or (room := host.cpu_room()) is not None
                                          and _fits(room, cpu) > 0):
                                blocked(False)
                                running[pool.submit(run_alone, f"{ready[0] + 1}/{count}",
                                                    asked[ready[0]])] = ready[0]
                            elif not active:
                                return
                            else:
                                blocked(bool(ready))
                                # Answered in this thread, whose held turn a busy go's
                                # `wait_busy` gives back and takes again (`_GATE_HELD`).
                                for ended in wait(active, GATE_POLL if ready else None,
                                                  FIRST_COMPLETED)[0]:
                                    if ended is replay:
                                        continue
                                    index, result = running.pop(ended), ended.result()
                                    if result is not None and index in going:
                                        if result[0] == SUITE_BUSY:
                                            blocked(False)
                                        answer(index, result)
                    except BaseException:
                        cancel.set()    # its siblings stop rather than wait out the limit
                        raise
                    finally:
                        blocked(False)

                def repeated_candidates(whole):
                    if not (full_landing and finish_all and replay is None
                            and len(whole) == 1 and whole == sorted(going)
                            and not (unrun or pending or paused or confirmed or sure()
                                     or silenced or starved or interrupted
                                     or omitted or shortened or over() or measure.short())):
                        return ()
                    index = whole[0]
                    if (index not in repeated
                            or any(i != index and (result is None or result[0] != 0 or result[2])
                                   for i, result in enumerate(results))):
                        return ()
                    code, _, killed, tests, _ = repeated[index]
                    if not (code and not killed and ran_to_end(code) and tests):
                        return ()
                    return tuple(dict.fromkeys(
                        test for test in tests if _in_tests(test, passed_alone)))

                for index in which:
                    answer(index)
                while True:
                    side_by_side()
                    for shard, (index, resume) in list(paused.items()):
                        tests = confirmed[shard]
                        confirmed[shard] = steady(tests)
                        if tests and not confirmed[shard]:
                            del paused[shard], confirmed[shard]
                            going[index] = resume
                            answer(index)
                    if sure():    # maybe only now, by a sibling's tests: these reds stand
                        for index in repeated.keys() & going.keys():
                            answer(index, repeated[index])
                    elif pending and not over():    # a sibling passed what stopped these repeats
                        index = pending.pop()
                        results[index] = run_alone(f"{index + 1}/{count}", named[index][3])
                        going[index] = goes(index)
                        answer(index)
                        continue
                    if not going:
                        break
                    whole = sorted(going)
                    if replay is not None:
                        whole.remove(pieces_left.early)
                    candidates = repeated_candidates(whole)
                    if whole and before_replay is not None:
                        if before_replay(candidates) and candidates:
                            stop_whole = True
                            answer(whole[0], repeated[whole[0]])
                            whole = []
                    if whole and (rest := unpassed(whole)) and not over():
                        # A whole replay could show one thing more, a failure that needs other files
                        # before it, so this proves no whole pass.  Of 106 pieces gone whole again 99 passed
                        # and five failed by other flakes, and in five days they held one line's changes for
                        # 7.7 hours (25 Dec 2026 to 2 Jan 2027).
                        shards = [f"{index + 1}/{count}" for index in whole]
                        if log is not None:
                            log(f"AK_SHARD={', '.join(shards)} failed only by tests that passed run alone: "
                                f"what no piece passed runs once more in its place, {len(rest)} of its tests")
                        code, _, killed, _, ran = attempt(shards[0], rest, turn=True, wavers=False)
                        if not code and not killed and set(rest) <= set(ran):
                            omit(whole, ", then with all in their files and every test no piece had passed: "
                                        "its whole replay was omitted")
                            shortened.update(shards)
                            whole = []
                    spare = (whole and spare_replay and (tests := settled_by())
                             and spare_replay(tests))
                    # Asked last: reading the records above can outlast the limit.
                    if spare and not over() and not measure.short():
                        spare()
                        why = "; ".join(f"AK_SHARD={share} already fails the check, "
                                        f"{' '.join(names)} having failed again alone"
                                        for share, names in sorted(confirmed.items()))
                        omit(whole, f"; its whole replay was omitted: {why}")
                        whole = []
                    if whole:
                        if hold is None and not over():
                            turn_here(False)
                        if hold is not None:
                            hold.suite((cpu, mem))
                        attempts(whole)
                    if replay is not None:
                        index = pieces_left.early
                        result, replay = replay.result(), None
                        if result is not None:
                            results[index], doubtful = result, True
                            whole.append(index)
                    if hold is not None:
                        hold.alone()
                    for index in sorted(whole):
                        answer(index, results[index])

            pending = sorted(set(named) - retried, reverse=True)
            # Later named reds keep their helper output.
            alones.update((f"{index + 1}/{count}", None) for index in named if index not in retried)
            # never started, or lost by a machine, once a red confirmed alone settled a landing's
            # check (`repeat`)
            unrun = [index for index, result in enumerate(results) if result is None]
            ours = [index for index in range(count)
                    if index not in unrun and (index not in named or index in retried)]
            # Stopped for silence or killed for memory beside its siblings, a piece goes again
            # alone, after them: its first go may have lacked what they used.
            last = [index for index in ours if f"{index + 1}/{count}" in silenced | starved]
            go_again([index for index in ours if index not in last])
            for index in last:
                go_again([index])
            started = {f"{index}/{count}": result
                       for index, result in enumerate(results, 1) if result}
            # An omitted replay keeps its red exit, but only its flaky record shows output.
            shown = started.keys() - omitted.keys()
            reds = sum(1 for shard in shown if started[shard][0])
            red_share, share = shares(reds, len(shown) - reds + len(flakes))
            flakes = [flaky_text(record, share) for record in flakes]
            # Leave a red piece last: diagnostics read the first failure line or the last
            # line outside flaky records.
            for shard, (code, piece, killed, _, _) in sorted(
                    started.items(), key=lambda item: item[0] not in omitted):
                text = omitted.get(shard)
                if text is None:
                    with piece.open("rb") as whole:
                        text = turns.cut_file(whole, 0, run_dir or activity.parent,
                                              f"{activity.stem}-AK_SHARD-{shard.replace('/', '-of-')}",
                                              red_share if code else share)
                    if code and not killed and alones[shard]:
                        text = f"{alones[shard]}\n{text}"
                ended = ("killed at the limit" if killed else OUT_OF_MEMORY
                         if shard in starved else f"exit {code}")
                (red if code else chunks).append(f"--- AK_SHARD={shard} ---\n"
                    f"[{ended}]\n{text}".rstrip())
            if not any(where) and not unrun and not any(
                    killed for _, _, killed, _, _ in started.values()):
                measure.paced(path, count)
            measure.overflowed(path, mem)
            if unrun:
                chunks.append(f"not finished, AK_SHARD={pieces_left.early + 1}/{count}'s failed "
                              "tests having failed again alone: "
                              + " ".join(f"AK_SHARD={index + 1}/{count}" for index in unrun))
            text = "\n\n".join(chunks + red + flakes)
            if append_summary:
                output.write(("\n" + text + "\n").encode())
                output.flush()
            if pieces is not None:
                for share, (code, _, killed, _, _) in started.items():
                    pieces[share] = (None if killed else OUT_OF_MEMORY if share in starved
                                     else SHORTENED if share in shortened else code)
            if clean_timings is not None:
                began = time.monotonic()
                try:
                    if (flaky is not None and full_landing
                            and count >= 2 and starts == count and helper_starts == 0
                            and len(first_shards) == count and away is None and not any(where)
                            and not pieces_left.lost and not unrun and not cancel.is_set()
                            and not silenced and not starved and not measure.short()
                            and not flakes and not flaky and not confirmed and len(results) == count
                            and all(result is not None and result[0] == 0
                                    and not result[2] and not result[3] for result in results)):
                        run_record.stop_check(run_dir)
                        try:
                            sample = suite_times.inventory(
                                [result[1] for result in results])
                        except run_record.StopRequested:
                            raise
                        except Exception:
                            sample = None
                        run_record.stop_check(run_dir)
                        if sample is not None:
                            clean_timings[command] = sample
                finally:
                    if on_wait is not None:
                        on_wait(time.monotonic() - began)
            if timed is not None:
                for go, test in printed:
                    suite_times.add(timed, {test: go.kept.get(test)})
            return next((code for code, *_ in started.values() if code), 0), text, any(
                killed for _, _, killed, _, _ in started.values())


def _running_commands(pid):
    """The live leaves of a command, before its group is ended."""
    table = watch._proc_table()
    found = {pid}
    # A shell can exit while its background child still holds the output pipe.
    # Its group keeps that child with the command after reparenting.
    for child in table:
        try:
            if os.getpgid(child) == pid:
                found.add(child)
        except OSError:
            pass
    while True:
        children = {child for child, (parent, _, _) in table.items()
                    if parent in found} - found
        if not children:
            break
        found.update(children)
    live = {child: row for child, row in table.items()
            if child in found and row[1] not in ("Z", "X")}
    parents = {row[0] for row in live.values()}
    running = []
    for child, (_, _, args) in live.items():
        if child in parents or not args:
            continue
        birth = host.process_identity(child)
        if birth is None:
            continue
        command = " ".join(" ".join(args).split())
        if len(command) > 160:
            command = command[:159] + "…"
        elapsed = max(0, int(time.time() - birth["started_at"]))
        running.append(f"{command} ({elapsed}s)")
    return running


def _git_realpath(entry):
    """Resolve `entry` component-by-component as Git's `strbuf_realpath` does for ceilings."""
    resolved, parts, hops = Path(os.sep), deque(p for p in entry.split(os.sep) if p), 0
    while parts:
        part = parts.popleft()
        if part == ".":
            continue
        if part == "..":
            resolved = resolved.parent
            continue
        candidate = resolved / part
        try:
            mode = os.lstat(candidate).st_mode
            if not stat.S_ISLNK(mode):
                resolved = candidate
                continue
            hops += 1
            if hops > 33:  # Git's `strbuf_realpath` checks `num_symlinks++ > MAXSYMLINKS` (32)
                return None
            target = os.readlink(candidate)
        except OSError:
            return None
        if os.path.isabs(target):
            resolved = Path(os.sep)
        parts.extendleft(reversed([p for p in target.split(os.sep) if p]))
    return str(resolved)


def _git_ceilings():
    """Ceiling directories from `GIT_CEILING_DIRECTORIES`, matching Git's strict/raw rules."""
    ceilings, canonicalize = set(), True
    for entry in os.environ.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep):
        if not entry:
            canonicalize = False
            continue
        if not os.path.isabs(entry):
            continue
        path = (_git_realpath(entry) if canonicalize else
                entry[:-1] if entry.endswith(os.sep) else entry)
        if path and path != os.sep:
            ceilings.add(path)
    return ceilings


def _has_git_checkout(cwd):
    """Whether `cwd` sits in or points at a Git checkout whose gate inventory must succeed.

    Only provable absence skips the checked before/after listings: a plain or scratch workspace
    has no checkout work to protect, whereas any `.git` marker within Git's discovery ceiling
    (even a broken file or dangling link) or any explicit `GIT_DIR` (even empty) must complete
    both Git reads before marking paths as artifacts.
    """
    if "GIT_DIR" in os.environ:
        return True
    try:
        here = Path(cwd).resolve()
    except (OSError, RuntimeError):
        return True
    ceilings = _git_ceilings()
    for directory in (here, *here.parents):
        if directory != here and str(directory) in ceilings:
            break
        try:
            os.lstat(directory / ".git")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
        return True
    return False


def _before_artifacts(cwd, artifacts, git_env=None):
    # Only a complete checkout diff may mark paths as gate artifacts; None or a plain directory skips both reads.
    return (set(gitcall.dirty_paths(cwd, env=git_env, check=True))
            if artifacts is not None and _has_git_checkout(cwd) else None)


def _update_artifacts(cwd, artifacts, before, git_env=None):
    if before is None:
        return
    after = set(gitcall.dirty_paths(cwd, env=git_env, check=True))
    gitcall.update_artifacts(artifacts, before, after)


@contextmanager
def checkout_artifacts(cwd, artifacts):
    """Record what a gate newly dirties in `cwd` once around concurrent `run_done_when` calls
    (each passing `artifacts=None`), skipping both reads outside a Git checkout or on abort."""
    before = _before_artifacts(cwd, artifacts)
    yield
    _update_artifacts(cwd, artifacts, before)


def run_done_when(cmds, cwd, log_path, artifacts, limit=None, log=None, silence=None,
                  run_dir=None, heavy=False, marks=None, shard=None, pieces=None, only=None,
                  confirmed=None, flaky=None, checked=None, exits=None, timings=None,
                  took=None, absent=None, known=None, blamed=False, chosen=False,
                  clean_timings=None, excluded=None, fill=(), deciding=None,
                  before_replay=None, spare_replay=None, helper_free=None, night=False,
                  stop_after=None, seen=None, missing=None, failed=None, git_env=None,
                  split_attempts=None, retry_commands=True, snapshot=..., finish_all=False, owed=None):
    """Run commands while they produce output, with a ceiling on the whole list.

    Each command gets its own silence window. The list's ceiling never resets,
    so a command that prints forever still fails the round. Output goes straight
    to the gate log so the external stall ladder sees the same activity.

    A stopped gate is a failed gate, never a stopped run: the fixer round runs as it does
    for any other failure.  Whatever the commands newly dirty -- __pycache__, build output
    -- goes into `artifacts`: that is the loop's own droppings, not the executor's work,
    and commit_leftovers must never hand it to the reviewer.

    The commands run seatless, as the workers do: an `ak run` or a smoke suite a done-when
    starts is launched from no seat, so it is nobody's to report and in no seat's tally.

    No command starts on a stopped run: each one asks first, so a stop that lands
    mid-list aborts the gate instead of running commands no record wants anymore.
    If `stop_after(index, code)` returns true for a command's zero-based position and
    final exit after retries, the list ends there with the results so far.

    With `retry_commands=False` the first command exit stands, even if busy. Otherwise
    a command that exits non-zero runs once more at once, within the same ceiling, and the
    re-run decides it: under load a timing test fails by chance far more often than a change
    breaks it.  A pass that took the re-run is said, not hidden -- a `flaky:` record after
    the command's keeps the lines the failed run printed that its passing re-run did not,
    comparing without numbers, hex ids or absolute paths, in their order, at most 20.
    It names a file in the run directory holding the whole failed output for the run's
    follow-ups. A killed
    command is not re-run: it spent the silence window or ceiling, which a second go would
    only spend again.

    A sharded list places each suite as it starts and takes a local turn for each plain
    command when `heavy`. Other heavy lists share one turn. The ceiling excludes waits
    for turns. A heavy command that exits `SUITE_BUSY` never ran: it is no failure and no
    re-run, it gives its turn back for a poll (`busy_turn`) and runs again.

    `marks`, a list, gets each command's result after validation, in order -- None for one
    killed at the limit or never run, and none for those after a kill: what decides a proof,
    never the text, which a command can print anything into. `exits` keeps each piece's attempt
    exits as a list (None for a kill), before coverage validation, so names cannot hide a flake.
    `pieces`, a dict, gets `run_suite`'s final results by command then share; `shard` runs
    every command as that one piece alone, a command like any other, its re-run included,
    and with `only` just those of its tests.  `confirmed`, a dict, gets by command what
    `run_suite` confirms. A whole command retried here confirms names only when both
    attempts ran to completion and named the same failures. `split_attempts`
    gets each split attempt's original share, whether it ran selected tests and its set of
    failed names, or None for an unclear attempt. Empty refusals leave no entry. `flaky`, a
    list, the tests it found failing, then passing, those a command run whole named failed
    before its re-run passed among them.  `checked`, a check's `(run directory, round, kind,
    tree)`, has each run of a command, or of a piece of one, leave its row in history
    (`history.check`), a re-run one of its own, and the tests it names red and flaky theirs
    (`history.test_reds`): with `blamed`, a landing check's, the flaky alone, as its reds are
    kept by the verdict that blames them on a change (`land.check_line`).
    The test files' times the commands printed are kept (`suite_times`) before the log, whole
    until then, takes `text`, its capped form. `timings`, a dict, gets ({file: seconds}, piece count)
    from this pass alone for each passing command and, with `finish_all`, red commands too.
    Before that cap, `took` gets each passing command's last
    go's seconds, charged to the ceiling as they are: its waits for a turn aside, and the
    local CPU seconds of every go in the list (`_local_cpu`), 0 where none is.  `absent` is
    `run_suite`'s, for one command, and `known`, a dict, its by command.
    With `chosen`, a round's (`roundloop.chosen_tests`), `only` lists the tests it chose
    from the time record (`round_tests.chosen`), which holds while the round goes: the check keeps
    no times, as a resumed round chooses from it again, and the re-run of a `shard` is handed them
    less those its first go named as not there and not as run, as the record keeps a part while
    its file exists and no change fixes one its file lost; where that leaves none, no re-run goes,
    as a go of none would end green on nothing: the first go's red row stands, and where it passed
    all else its tree holds (`passes_what_it_holds`), which is none, the go is neither pass nor
    fail, the list answering None where nothing else failed. The same holds for a group added
    only to fill spare time if its first go exits 0 without reporting any tests. Times can
    come from another check even when the suite ignores AK_ONLY and AK_RAN.
    A first go killed or not ended by its runner (`ran_to_end`) named what it reached,
    not what its tree lacks, and makes no test flaky:
    its re-run is handed them all, whatever it named as not there, in order, then each part of one
    it named failed and showed ran (`_shown_run`), and decides, unless it passed all else its tree
    holds and named failed only tests it named as not there and not as run, or parts of them, that
    no go showed ran, none named as run on any go nor with a part so named (`replayed`): the rest,
    if any, go once more.  Otherwise, where the first go was
    not killed and named failed tests (`AK_FAILED`) among those left or a part of one (`<test>::...`
    or `<test>#...`) not named as not there and not as run (`AK_NOT_THERE`), the re-run is handed
    just those, as named, and those left it did not name as run (`AK_RAN`), as a runner stopping
    at its first failure never reaches them; where that re-run was handed less than those left
    and passes, those failed tests are flaky on record and the command runs once more handed all
    that were left, and that go decides the check (a failing one noting `NEEDS_BEFORE` above its
    output when the re-run ran just the failed tests and this go failed one of them again,
    `PASSED_ALONE` when it did not, or `PASSED_WITH_UNRUN` when the re-run ran unrun ones too), as
    a failure can need the tests that ran before them.  Its `flaky:`
    record names what the first go lacked, and nothing named as not there and not as run is a
    flaky test: a first go that named no other failure and passed all else its tree holds
    (`passes_what_it_holds`) leaves none, as a follow-up could fix nothing.  A lander's check
    runs without it: it reads a red go and a green one as a flake that blames nobody, and counts
    a part not there by that rule.
    `clean_timings`, a dict cleared on every use, gets after the whole list passes each
    unique, clean local full-landing split's `suite_times.inventory` tuple by command.
    `excluded` gets the seconds outside the ceiling and the cost of retrying the check,
    spent waiting for turns and collecting those samples.  `before_replay`, `spare_replay` and `owed`
    are `_run_suite`'s, and so is `helper_free`, for the first run of the first command alone.
    With `night`, a failed night's tests on the target (`roundloop.check_fix_on_tip`, a `shard`
    and `only`), the whole of `silence` holds: a pace the suite's small pieces set would stop a
    list only slow.  Each go is held to what it reported by `run_suite`'s `replayed`, none
    before it.  One exiting 0 that leaves a test unnamed as run, or names a failure or a test it
    ran as not there, is red with no re-run, as its runner would report the same again.
    A check of kind `chosen` that is one command, clean on its first go (`_run_suite`'s
    `clean_start`), leaves in its `history.check` dict as `selected` the seconds of each of `only`.
    A landing or tip suite that can run in pieces but runs whole (`Unsharded`) is handed AK_RAN,
    and its pass leaves there as `timings_complete` whether its times answer for each test it ran.
    """
    # A fallback still belongs to the slot that asked the helper.
    if run_dir is None:
        snapshot = None
    elif snapshot is ...:
        snapshot = check_activity.worker_state(run_dir)
    concurrent = bool(snapshot and (chosen or checked and checked[2] == "base-proof"))
    if clean_timings is not None:
        clean_timings.clear()
    limit = 3600 * run_record.CEILING_HOURS if limit is None else limit
    silence = 60 * run_record.SILENCE_MINUTES if silence is None else silence
    before = _before_artifacts(cwd, artifacts, git_env=git_env)
    chunks, ok, held_none = [], True, False
    requested = None if chosen else exported(cmds)
    if requested is not None:
        requested.update(only or ())
    observed = {}
    fill_only = chosen and only and all(test in fill for test in only)
    spent, killed, kept = None, False, ""   # the command the limit ran out on, whether it had
                                            # begun, and the output it had produced by then
    reason, running = [], []
    held = [] if absent is None else absent     # a go's not there, where it passed all else
    out_seen, out_missing = seen, missing
    cpu = {}    # local CPU seconds by command across retries and repeated commands

    def stopped(why, pid):
        reason.append(why)
        running.extend(_running_commands(pid))

    # a command run as one piece is the one command it is: its output read and re-run as any
    split = names_shard if shard is None else lambda _: False
    clean = ({} if clean_timings is not None
             and _whole_check(checked, "landing", blamed, chosen, shard, only, known) else None)
    counts = Counter(cmds) if clean is not None else None
    asked = time.time()     # the first command's wait holds the heavy-suite turn's; a later
                            # one is asked for as the one before it ends
    with list_turn(run_dir, log_path, log, cmds, cwd, heavy=heavy, shard=shard):
        clock = getattr(gitcall._RUN_CONTEXT, "check", time).monotonic
        deadline = clock() + limit
        def waited(seconds):
            nonlocal deadline
            deadline += seconds
            if excluded is not None:
                excluded.append(seconds)
        log_path.write_text("")
        for index, cmd in enumerate(cmds):
            # its own stops alone: a hang can end in tests that failed alone, and the list go on
            del reason[:], running[:]
            own_known = (known or {}).get(cmd, ())
            first_span = None   # the gate log's byte span of a first run that failed, while its
                                # re-run decides: the flaky diff reads whole runs
            named = []          # the tests this command's run named failed
            reds = {} if confirmed is not None or checked is not None else None
            flakes = [] if flaky is not None or checked is not None else None
            busy = False
            # stopped sooner at its suite's pace on its first go; a second has the rest
            window = quiet_window(cmd, cwd, run_dir, silence) if heavy and not night else None
            rest = silence - (window or 0)
            how = "failed"
            handed = only
            whole = alone = flaked = narrow_failed = None
            recorded = set()    # flaky tests already written for this command, so a later write
                                # never duplicates one reported again on the whole go
            lacked, seen, missing = ([], [], []) if chosen else (None, out_seen, out_missing)
            replayed = None     # after an interrupted first go, what its goes named as run
            flake = True        # a red go then a green one
            raw = {} if exits is not None or timings is not None or fill_only or night else None
            first_attempt = True
            last_go = None

            def record_flake(rerun_span, tests):
                # blank lines dropped: a record is what lies between two, and these are one
                # both runs read whole from the gate log: the capped `out` starts mid-output
                # on a chatty suite, which hides a failure above the cap and frames shared
                # lines the re-run's own window dropped as lines it never printed
                with log_path.open("rb") as progress:
                    progress.seek(first_span[0])
                    failed = progress.read(first_span[1] - first_span[0])
                    progress.seek(rerun_span[0])
                    rerun = progress.read(rerun_span[1] - rerun_span[0])
                if flakes is not None:
                    flakes.extend(tests)
                return flaky_text(flaky_record(cmd, failed, [rerun], log_path, run_dir, log, how))

            placement = getattr(_GATE_HELD, "first", None)
            if placement and not split(cmd):
                _GATE_HELD.first = ()
                release_turn()
                if _GATE_HELD.trees:
                    helper.finish(_GATE_HELD.trees.pop(_GATE_HELD.away.alias))
            local = heavy and not split(cmd) and placement is not None and not _GATE_HELD.hold
            if local and clock() < deadline:
                began = clock()
                _GATE_HELD.hold = _GATE_HELD.home(cmd, keep_log=True)
                waited(clock() - began)
            while True:
                run_record.stop_check(run_dir)
                left = deadline - clock()
                if left <= 0:
                    break
                # a suite split into pieces leaves a row for each piece (`run_suite`)
                chosen_go = [test for test in handed
                             if whole is None or test not in narrow_failed] if chosen else None
                with log_path.open("ab") as progress, history.check(
                        None if split(cmd) else checked, cmd, asked,
                        narrow=whole is not None) as ended:
                    progress.write(f"$ {cmd}\n".encode())
                    progress.flush()
                    offset = progress.tell()
                    sample_clean = (clean if clean is not None and first_attempt
                                    and counts[cmd] == 1 and split(cmd)
                                    and reds is not None and flakes is not None else None)
                    clean_start = ([] if chosen and first_attempt and only and shard == "1/1"
                                   and len(cmds) == 1 and checked is not None
                                   and checked[2] == "chosen" else None)
                    whole_suite = (isinstance(cmd, Unsharded) and names_shard(str(cmd))
                                   and shard is None and checked is not None
                                   and checked[2] in ("landing", "tip"))
                    if clean_start is not None:
                        started = time.monotonic()    # the review can pause the limit clock
                    first_attempt = False
                    clashed = [] if deciding is not None else None
                    failures, reports = [], {}      # this go's alone
                    # The summary loses raw filename bytes. Write it only after timing the log.
                    code, piece_text, killed = run_suite(
                        cmd, left, activity=log_path, later=window and rest, append_summary=False,
                        retrying=first_span is not None, snapshot=snapshot,
                        concurrent=concurrent,
                        silence=rest if first_span is not None else window or silence,
                        on_timeout=stopped, cwd=str(cwd), output=progress,
                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                        run_dir=run_dir, log=log, on_wait=waited, measure=heavy, shard=shard,
                        pieces=None if pieces is None else pieces.setdefault(cmd, {}),
                        only=handed, confirmed=reds, flaky=flakes, named=named,
                        chosen=chosen_go, timed=reports,
                        # Whole commands retry here; their named outcomes must wait for that.
                        checked=checked if split(cmd) else None, asked=asked, raw=raw,
                        absent=held, lacked=lacked, seen=seen, missing=missing, failures=failures,
                        replayed=[] if night else replayed, used=ended,
                        known=own_known, blamed=blamed, clean_timings=sample_clean,
                        clashed=clashed, before_replay=before_replay, spare_replay=spare_replay,
                        helper_free=helper_free, clean_start=clean_start, split_attempts=split_attempts,
                        finish_all=finish_all, owed=owed,
                        **({"whole": ended} if whole_suite else {}),
                        **({"git_env": git_env} if git_env is not None else {}))
                    helper_free = None
                    ended["exit"] = None if killed else code
                    end = progress.tell()
                    if whole_suite and code == 0 and not killed:
                        began = clock()
                        ended["timings_complete"] = suite_times.timings_complete(
                            log_path, ended.get("ran"), offset)
                        waited(clock() - began + ended.get("reading", 0))
                    if clean_start:
                        elapsed = time.monotonic() - started
                        began = clock()     # the go's own seconds leave this read out
                        costs = suite_times.selected(log_path, only, clean_start[0])
                        if costs is not None:
                            ended["selected"] = costs
                            # Setup is what is left of the go, so no test may leave its time out.
                            if deciding is not None and None not in costs.values():
                                deciding["setup"] = elapsed - math.fsum(costs.values())
                        waited(clock() - began)
                go = left - (deadline - clock())
                # The next command or retry can append its header to an unterminated PASS line.
                if not split(cmd) and (requested is not None or timings is not None):
                    reports = _without_failed_times(
                        suite_times.reported(log_path, offset), failures)
                suite_times.add(observed, reports)
                cpu[cmd] = cpu.get(cmd, 0) + _local_cpu(ended)
                if log is not None and run_dir is not None:
                    turns.memory_cap_note(run_dir, log)
                if not retry_commands:
                    unreported = False
                    break
                if heavy and code == SUITE_BUSY and not killed:
                    if failed is not None and (seen or named or missing or held or flakes):
                        failed.extend(named)
                        unreported = False
                        break
                    if log is not None and not busy:
                        log(f"done-when: busy: {cmd} exited {SUITE_BUSY}; it runs again "
                            "each poll, its heavy suite turn given back meanwhile")
                    busy = True
                    waited(busy_turn(run_dir, log_path, log))
                    del named[:]
                    continue
                asked = time.time()
                if deciding is not None and chosen:
                    if _a_cost(peak := ended.get("peak_mb")):
                        deciding["peak_mb"] = max(peak, deciding.get("peak_mb", 0))
                    clean = bool(code and not killed and ran_to_end(code))
                    go_failed = [test for test in failures if test not in missing] if clean else []
                    unrun = [test for test in handed if test not in seen and test not in lacked]
                    last_go = (go_failed, unrun, bool(clean and go_failed and not clashed))
                if code == 0 and whole is not None:
                    # passing narrowed, they failed, then passed, whatever the whole set does next;
                    # write now so a stop or kill during the whole go still keeps the flaky row
                    flaked = record_flake((offset, end), again)
                    if flakes is not None:
                        fresh = [test for test in dict.fromkeys(flakes) if test not in recorded]
                        recorded.update(fresh)
                        if flaky is not None:
                            flaky.extend(fresh)
                        if not split(cmd):
                            history.test_reds(checked, {}, fresh, own_known)
                        del flakes[:]
                    handed, whole, alone = (
                        whole, None, PASSED_WITH_UNRUN if chosen_go else PASSED_ALONE)
                    del named[:]
                    continue
                if replayed is not None:
                    replayed += seen
                    if held:
                        # the first go to tell what its tree lacks, naming failed only what is not
                        # there: the rest goes once more, and never again, as each of those ran here
                        handed = [test for test in handed if test not in held]
                        how += f", lacking {' '.join(held)}"
                        if handed:
                            continue
                # Keep unnamed's failed coverage check on record, never a cached pass.
                unreported = (fill_only and first_span is None and raw.get(shard) == [0]
                              and not (seen or missing or failures or flakes))
                unproven = night and raw[shard][-1] == 0    # its runner's own exit
                if unreported or unproven or code == 0 or first_span is not None or split(cmd):
                    break
                if killed:
                    if not window or reason[-1:] != ["silence"]:
                        break
                    how = f"was stopped after {window / 60:g} min of silence"
                    del reason[:], running[:]     # a stop of its second go is the one to name
                first_span, first, named = (offset, end), named, []
                if chosen and (killed or not ran_to_end(code)):
                    # it names what it reached, not what its tree lacks: all go again, in order,
                    # with each part of them it failed and shows ran, as a group's run shows no
                    # part of it ran; no failure an interruption cut short makes a test flaky
                    live = _shown_run(only, seen, failures)
                    handed = only + [test for test in live
                                     if test not in only and _in_tests(test, only)
                                     and suite_times.runner_path(test)]
                    replayed, first = seen + live, []
                    continue
                if missing:
                    # a test or part named as not there and not as run never ran: no flake
                    first = [test for test in first if test not in missing]
                if lacked:
                    handed = [test for test in only if test not in lacked]
                    if not handed:
                        break
                    how += f", lacking {' '.join(lacked)}"
                    # red by what no change fixes, where it named no other failure and passed
                    # all else: a file handed whole names a failure as one of its parts
                    flake = bool(first) or not held
                failed_in_handed = chosen and not killed and [
                    test for test in first if _in_tests(test, handed)]
                if failed_in_handed:
                    retry = list(dict.fromkeys(
                        item for test in failed_in_handed
                        for item in ([test] if suite_times.runner_path(test)
                                     else [h for h in handed if _in_tests(test, [h])])))
                    # a test it named as run and not as failed passed: not so one it never reached
                    narrow = retry + [item for item in handed
                                      if item not in seen and item not in retry]
                    if set(handed) - set(narrow):
                        whole, handed, narrow_failed = handed, narrow, retry
                    elif (set(narrow) != set(handed)
                          and any(not suite_times.runner_path(t) for t in failed_in_handed)):
                        handed = narrow
                    again = [test for test in failed_in_handed if suite_times.runner_path(test)]
                else:
                    again = []
                # A whole retry can clear an interruption without proving any named test failed.
                if killed or not ran_to_end(code):
                    first = []
            if local:
                release_turn()
            if exits is not None:
                exits.extend(raw.values())
            if left <= 0 and (first_span is None or alone):
                # the list is out of time: starting this go would give it a limit of its own
                spent, killed, kept = cmd, False, ""
                chunks.append(f"$ {cmd}\n[not run: the done-when limit was already spent]")
                if flaked is not None:
                    chunks.append(flaked)
                if marks is not None:
                    marks.append(None)
                break
            if unreported or (lacked and held and not handed):
                held_none = True
            else:
                ok &= code == 0
                if deciding is not None and chosen and code != 0:
                    deciding["failed"], deciding["unrun"], deciding["explained"] = (
                        last_go or ([], [], False))
            if timings is not None and (code == 0 or finish_all) and not killed:
                # A red command's passes can stand on the rebuilt stack. A flaky
                # case rules out its file's pass just as a failed case does.
                if code:
                    reports = _without_failed_times(reports, flakes)
                timings[cmd] = suite_times.resolve_labels(reports), max(1, len(raw))
            if took is not None and code == 0 and not killed:
                took[cmd] = go, cpu[cmd]
            if marks is not None:
                marks.append(None if killed else code)
            if split(cmd):
                out = piece_text
            else:
                if (shard is None and first_span is not None and reds
                        and (left <= 0 or set(first) != set(reds["1/1"]))):
                    reds["1/1"] = []
                with log_path.open("rb") as progress:
                    out = turns.cut_file(progress, offset, run_dir or log_path.parent,
                                         log_path.stem)
                if code and not killed and alone:
                    note = (_after_passed_alone(again, [test for test in named if test not in missing])
                            if alone == PASSED_ALONE else alone)
                    out = f"{note}\n{out}"
            chunks.append(f"$ {cmd}\n[{'killed at the limit' if killed else f'exit {code}'}]\n"
                          f"{out}".rstrip())
            if flaked is None and first_span is not None and code == 0 and flake:
                flaked = record_flake((offset, end),
                                      [t for t in first if suite_times.runner_path(t)])
            if flaked is not None:
                chunks.append(flaked)
            fresh = [test for test in dict.fromkeys(flakes) if test not in recorded] if flakes is not None else ()
            if confirmed is not None:
                confirmed.setdefault(cmd, {}).update(reds)
            if flaky is not None:
                flaky.extend(fresh)
            if not split(cmd):
                history.test_reds(checked, {} if blamed else reds, fresh, own_known)
            if killed:
                spent, kept = cmd, out
                break
            if stop_after is not None and stop_after(index, code):
                break
    if spent is not None:
        ok = False
        if killed:
            tail = kept.strip().splitlines()
            last = tail[-1] if tail else "(no output)"
            if len(last) > 160:
                last = last[:159] + "…"
            cause = (f"{limit / 3600:g}h ceiling" if not reason or reason[0] != "silence" else
                     f"{silence / 60:g} min of silence" if not window else
                     f"{rest / 60:g} min of silence on its second go "
                     f"({window / 60:g} on its first, at its suite's pace)")
            stopped_line = f"done-when: stopped after {cause}: {spent} (last output: {last})"
            # each go a hang stopped names what still ran there, most often the same: once each
            stopped_line += "".join(f"; still running: {command}"
                                    for command in dict.fromkeys(running))
        else:
            stopped_line = (f"done-when: stopped after {limit / 3600:g}h ceiling: {spent} "
                            f"(the limit was spent before it could start)")
        chunks.append(stopped_line + ", and the commands after it, if any, were not run.")
        if log is not None:
            log(stopped_line)
    text = "\n\n".join(chunks)
    if requested is not None:
        suite_times.keep(cwd, log_path, requested, env=git_env, reports=observed)
    log_path.write_text(text)
    # The gate is over and its children are not the round's: a command that exited 0 may
    # still have left processes behind, and they die with the gate, however detached.
    worker.kill_marked(gitcall.run_child_env().get(worker.RUN_MARKER), log=log)
    _update_artifacts(cwd, artifacts, before, git_env=git_env)
    if clean_timings is not None and clean and ok and not held_none:
        clean_timings.update(clean)
    return (None if held_none and ok else ok), text


def run_round(cmds, cwd, log_path, artifacts, limit, log, silence, run_dir, checked=None):
    """A round's done-when list, on the suite helper first: one piece of the tree at HEAD, so a
    command reads what an earlier one left untracked, at the size of a piece of the repository's
    `tests:` suite, taking no heavy turn here.  Green there is the whole answer.  Anything else
    -- no helper, no recipe, no room, a red, the helper failing -- runs the list here at once
    (`run_done_when`), and that decides, below what the piece printed there.  A list naming
    AK_SHARD runs here, as a suite has its own way there (`run_suite`).  `checked` is as
    `run_done_when` takes it: the list on the helper leaves one row.  A helper where the list
    last ended red and then passed here on that tree is left out for the rest of the round: it
    would likely only be red there again, and the run here decides anyway."""
    say, there, asked = log or (lambda line: None), "", time.time()
    snapshot = check_activity.worker_state(run_dir)
    if cmds and not any(isinstance(cmd, Unsharded) or names_shard(cmd) for cmd in cmds):
        cost = suite_cost(gitcall.declared(cwd, "tests") or "", cwd, run_dir)[1:]
        from . import nightly
        # A night's check is its list's one command: beside it, another would read its names.
        night = nightly.selection(cmds[0]) if len(cmds) == 1 else None
        lines, only = ([night[0]], night[1]) if night else (cmds, None)
        # Each command's header is no record (`$ cmd`, then its exit): those are counted.
        # A leading newline on later headers keeps one from fusing onto an unterminated line.
        lead = r"\n"
        script = "\n".join(
            f"printf '{lead if i else ''}%s\\n' {shlex.quote(f'--- $ {cmd} ---')} && "
            f"bash -c {shlex.quote(line)} || exit"
            for i, (cmd, line) in enumerate(zip(cmds, lines)))
        there_command, files = pinned(script, suite_times.handed(cwd), only=only)

        def useful(alias):
            code = history.red_only_there(checked, cmds, alias)
            if code is None or not ran_to_end(code):    # a helper that lost the piece judged nothing
                return True
            say(f"done-when leaves out helper {machines.label(alias)}: this round the same commands "
                f"failed there (exit {code}), then passed here on the same tree")
            return False

        away, why = helper.start(*cost, cwd, lambda line: None, there_command, files=files,
                                 useful=useful if checked else None)
        if away:
            who = machines.label(away.alias)
            say(f"done-when on the suite helper {who}, as one piece")
            completed, evidence = None, ""
            try:
                with check_activity.prepare_worker(run_dir, snapshot) as publish:
                    piece = "1/1"
                    child = publish and publish.bind(piece, away.alias)
                    queued = child and publish.wait(piece)
                    run_record.stop_check(run_dir)    # a stop marked while it prepared starts none
                    # Fresh single-group split_id identifies this attempt while keeping repository_id NULL.
                    there_checked = (None if checked is None else
                                     (*checked[:4], f"{secrets.token_hex(12)}:1/1"))
                    with log_path.open("wb") as progress, history.check(
                            there_checked, "\n".join(cmds), asked, away.alias) as ended:
                        cmd = helper.piece(away, piece, there_command)
                        try:
                            code, _, killed = worker.limited(
                                cmd, limit, cwd=str(cwd), activity=log_path, output=progress,
                                env=suite_env(), silence=silence, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, on_child=child, on_wait=queued,
                                spare=publish and publish.lend_thread)
                        finally:
                            if publish:
                                publish.finished(piece)
                        if not killed and ran_to_end(code):
                            failed = helper.report_names(away, piece, ("failed",))["failed"]
                            reported, _ = _failure_report(failed, progress, 0)
                            if failed:
                                history.test_reds(checked, {piece: failed}, [])
                            # The box completed even if its report contradicts the raw exit.
                            completed = ended
                            if not code and reported:
                                evidence = " [raw exit 0]"
                                code = reported
                            if failed is None:
                                evidence += " [could not read AK_FAILED]"
                        ended["exit"] = None if killed else code
            except OSError as exc:
                # It never started (a list longer than one ssh argument may be): the shell's 126.
                log_path.write_text(f"{exc}\n")
                code, killed = 126, False
            finally:
                _finish_one(away, completed)
            run_record.stop_check(run_dir)
            with log_path.open("rb") as progress:
                out = turns.cut_file(progress, 0, run_dir or log_path.parent, log_path.stem)
            there = (f"On the suite helper {who}, as one piece: "
                     f"[{'killed at the limit' if killed else f'exit {code}'}]{evidence}\n{out}").rstrip()
            # A command that needs this host (its network, a file only it holds) is only
            # slower: red in the helper's offline VM, it runs here, which decides.
            if not killed and code == 0:
                if (requested := exported(cmds)) is not None:
                    suite_times.keep(cwd, log_path, requested)
                text = "\n\n".join([there, *(f"$ {cmd}\n[exit 0]" for cmd in cmds)])
                log_path.write_text(text)
                return True, text
            why = f"helper {who} " + ("stopped it at its limit" if killed else
                                      helper.failure(code))
        say(f"done-when runs here: {why}")
    ok, text = run_done_when(cmds, cwd, log_path, artifacts, limit, log, silence=silence,
                             run_dir=run_dir, checked=checked, snapshot=snapshot)
    if there:
        text = f"{there}\n\n{text}"
        log_path.write_text(text)
    return ok, text


def release_turn():
    """Let this thread's turn go so the next check takes a fresh one."""
    hold, _GATE_HELD.hold = getattr(_GATE_HELD, "hold", None), None
    if hold is not None:
        hold.release()
