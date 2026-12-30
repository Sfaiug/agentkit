"""Show a worker's checks and live landing commands on every run sharing their answer.

The check thread prepares the mappings outside history and the gate clock. Only the
display needs each child's birth ticks. They suffice within a live mapping
(it cannot survive a reboot), and exit invalidates even a report we couldn't replace.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import partial
import os
from queue import SimpleQueue
import re
import stat
import time

from . import activity, behind, box, config, gitcall, handback, history, host, look, piece_activity, record

on_child = ContextVar("on_child", default=None)
SUSPENDED = ()    # Only an executing command gives running() a truthy (reason, start).


class Waiting:
    """The helper hasn't admitted the piece yet. Only execution is truthy."""
    def __init__(self, since):
        self.since = since

    def __bool__(self):
        return False


@contextmanager
def _optional():
    try:
        yield
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        pass


def _owner(state):
    review = state.get("review") or {}
    owner = ("run_id", "pid", "process_identity", "started_at", "finished_at")
    revision = ("head_sha", "tree_sha", "passed_head_sha", "reviewed_head_sha")
    return {**{key: state.get(key) for key in owner},
            **{key: review.get(key) for key in revision}}


def _attempt(state):
    wait = state["waiting_on"]
    return {"line": wait["line"], "joined": wait["joined"],
            "interrupted_at": state.get("interrupted_at"), **_owner(state)}


@_optional()
def worker_state(run_dir):
    """Capture the slot before asking for a helper."""
    if run_dir is not None:
        return record.read_state(run_dir, nonblocking=True)


def _worker(state):
    birth = handback._birth(state)
    if (not birth or state.get("state") != "running" or state.get("slot_waiting")
            or state.get("launch_pending") or birth[0] <= 0 or birth[2] < 0):
        return
    run_id, started, slot = state.get("run_id"), state.get("started_at"), state.get("slot_started_at")
    if (run_id is not None and not isinstance(run_id, str)
            or started is not None and not record.finite_number(started)
            or slot is not None and not record.finite_number(slot)):
        return
    return dict(pid=birth[0], boot=birth[1], ticks=birth[2], run_id=run_id,
                started_at=started, slot_started_at=slot)


def _tick():
    return int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))


def _exited(pid, admission=False):
    reaped = piece_activity.client_exited(pid)
    if reaped:
        return True
    try:
        status = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return admission or reaped is not None
    # The watchdog can reap the client during waitid.
    return status or (reaped is not None and piece_activity.client_exited(pid))


class _Children:
    """A slow report must never hold up a pipe, a watchdog or another launch."""

    def __init__(self, admission=False):
        self.updates = SimpleQueue()
        self.executed = set()
        self.admission = admission
        self.spawned = {}

    @_optional()
    def bind(self, piece=None, place=None, *, retry=False, share=None):
        return partial(self, piece=piece, place=place, retry=retry or share in self.executed)

    @_optional()
    def wait(self, piece):
        @_optional()
        def queued():
            # The watchdog can reap the client before we drain its admission notice.
            # Even another child of ours could have its PID by then.
            self.spawned[piece] = _tick()
            self.updates.put((piece, Waiting(activity.time.time())))
        return queued

    def _exited(self, pid):
        return _exited(pid, self.admission)

    @_optional()
    def __call__(self, pid, piece=None, place=None, retry=False):
        # Leave birth ticks to the reader so the writer takes no launch descriptors.
        waited = self.spawned.pop(piece, None)
        tick = _tick() if waited is None else waited
        if self._exited(pid):
            if self.admission or waited is not None:
                self.finished(piece)
            return
        child = pid, tick, place, activity.time.time()
        report = None if place else box.current_report.get()
        # worker.boxed uses record.scratch under the run holding the log, which
        # can be a different run from every member sharing this check.
        scratch = report and f"{report.parent.parent.name}/{report.parent.name}"
        self.updates.put((piece, (child, retry, scratch)))

    @_optional()
    def finished(self, piece, executed=None):
        self.spawned.pop(piece, None)
        self.updates.put((piece, None))
        if executed is not None:
            self.executed.add(executed)

    def write(self, reports):
        live, queued = {}, {}
        shown_wait = False
        while update := self.updates.get():
            piece, launch = update
            if isinstance(launch, Waiting):
                if piece not in live:
                    queued.setdefault(piece, launch.since)
            else:
                live.pop(None, None)    # an unsplit command ends before any other starts
                queued.pop(piece, None)
                if launch is None:
                    live.pop(piece, None)
                else:
                    live[piece] = launch
            # Catch up with concurrent launches before encoding one snapshot.
            if not self.updates.empty():
                continue
            # A refused piece has no child whose exit could invalidate its wait.
            if not (live or queued or shown_wait):
                continue
            fields = {}
            if live:
                children, retries, boxes = zip(*live.values())
                fields["children"] = children
                fields["retries"] = tuple(child[0] for child, retry in zip(children, retries) if retry)
                if any(boxes):
                    fields["boxes"] = boxes
            shown_wait = bool(queued)
            if queued:
                fields["waiting"] = min(queued.values())
            for show in reports:
                with _optional():
                    show(**fields)

    def lend_thread(self, watch):
        # Called before any launch callback. The idle writer can give the
        # watchdog its thread without waiting on I/O or starting another one.
        self.updates.put(None)
        return self.pool.submit(watch).result

    @contextmanager
    def reporting(self, reports):
        with ThreadPoolExecutor(1) as self.pool:
            try:
                writer = self.pool.submit(self.write, reports)
                yield self
            finally:
                self.updates.put(None)
            writer.result()    # a stop must reach the checker, even at shutdown


@_optional()
def _close(report):
    # One failed cleanup must never replace a stop from another member.
    report.close()


def _delivery(state, line, merge):
    return {**_owner(state), "line": line, "commit": merge["commit"], "at": merge["at"],
            "delivery_sha": state.get("delivery_sha"), "merge_sha": state.get("merge_sha")}


def _same_delivery(saved, current):
    if not isinstance(saved, dict):
        return False
    current = current.copy()
    # The receipt precedes the merged record, the worker's ending and the health follower's SHA.
    if saved.get("delivery_sha") is None and current["delivery_sha"] == current["head_sha"]:
        current["delivery_sha"] = None
    if saved.get("finished_at") is None and record.finite_number(current["finished_at"]):
        current["finished_at"] = None
    if saved.get("merge_sha") is None and isinstance(current["merge_sha"], str):
        current["merge_sha"] = None
    return _same(saved, current)


def _same(saved, current):
    return saved == current and all(type(saved[k]) is type(v) for k, v in current.items())


def _own_worker(run_dir, state):
    attempt = _worker(state)
    if (attempt and handback._birth(state) == handback._birth(record.process_owner())
            and _same(_worker(worker_state(run_dir)), attempt)):
        return attempt


def prepare_worker(run_dir, snapshot):
    return prepare([(run_dir, snapshot)], kind="worker",
                   identify=partial(_own_worker, run_dir), admission=True)


@contextmanager
def worker_command(run_dir, snapshot, place):
    """Publish one admitted remote worker command without queuing or a writer thread."""
    opened = on_child = on_wait = None
    try:
        with _optional():
            if attempt := _own_worker(run_dir, snapshot):
                opened = ExitStack()
                show = opened.enter_context(activity.progress(
                    run_dir, "worker", clear_on_error=True, attempt=attempt, isolating=False))
                spawned = None

                @_optional()
                def on_wait():
                    nonlocal spawned
                    spawned = _tick()

                @_optional()
                def on_child(pid):
                    tick = _tick() if spawned is None else spawned
                    if not _exited(pid, admission=True):
                        show(children=((pid, tick, place, activity.time.time()),))
        yield on_child, on_wait
    finally:
        if opened is not None:
            _close(opened)


def _deliveries(left):
    owed = {}
    with _optional():
        owed.update((merge["run"], merge) for merge in left)

    def delivery(state):
        line = state["waiting_on"]["line"]
        if (merge := owed.get(state["run_id"])) and behind.matches(state, line, merge["at"]):
            return _delivery(state, line, merge)

    return delivery


def prepare_behind(runs, left, *, isolating=False):
    # Use the same snapshots for the check and its investigation, even after a resume.
    return prepare(runs, isolating=isolating, kind="behind", identify=_deliveries(left))


@_optional()
def _since(hold, attempt, now):
    if not hold or not (member := hold["members"].get(attempt["run_id"])):
        return
    since, at, ends = member["since"], hold["at"], hold["ends"]
    matches = _same_delivery if "commit" in attempt else _same
    if (all(map(record.finite_number, (since, at, ends))) and 0 < since <= at <= now < ends
            and matches(member["attempt"], attempt)):
        return since


@_optional()
def hold(held, snapshots, left=None):
    """Keep the age of each uninterrupted wait, even when the batch grows."""
    now, ends = held.window
    previous = held.start.pop("suite_hold", None)
    identify = _attempt if left is None else _deliveries(left)
    members = {}
    for directory, state in snapshots:
        with _optional():
            if state["run_id"] == directory.name and (attempt := identify(state)):
                since = _since(previous, attempt, now) or now
                members[directory.name] = {"attempt": attempt, "since": since}
    if members:
        held.start["suite_hold"] = held.suite_hold = {"at": now, "ends": ends, "members": members}


@_optional()
def _read_hold(turn):
    return behind.read_receipt(turn.with_suffix(".passes")).get("suite_hold")


@_optional()
def suite_hold(run, state, now, owed=None):
    """The last refusal for this still-parked attempt or still-unproven merge."""
    from . import deliver, land
    verdict = (state.get("review") or {}).get("verdict")
    if run != state.get("run_id") or verdict == "FAIL" or state.get("verdict") == "FAIL":
        return
    if owed:
        attempts = (_delivery(state, *entry) for entry in owed)
    else:
        if verdict != "PASS" or not land.member(state) or not land.unchecked(state["waiting_on"]):
            return
        attempts = (_attempt(state),)
    for attempt in attempts:
        if turn := deliver.saved_turn_path(attempt["line"]):
            hold = look.once(("suite_hold", turn), lambda: _read_hold(turn))
            if (since := _since(hold, attempt, now)) and (owed or not record.process_active(state)):
                return since, hold["ends"]


@contextmanager
def prepare(members, *, isolating=False, kind="landing", identify=_attempt, admission=False):
    opened = token = children = None
    try:
        with _optional():
            opened, reports = ExitStack(), []
            for directory, state in members:
                with _optional():
                    if not (attempt := identify(state)):
                        continue
                    report = ExitStack()
                    opened.callback(_close, report)
                    progress = activity.progress(directory, kind, clear_on_error=admission,
                                                 attempt=attempt, isolating=isolating)
                    reports.append(report.enter_context(progress))
            children = opened.enter_context(_Children(admission).reporting(reports)) if reports else None
        with _optional():
            token = on_child.set(children)
        yield children
    finally:
        if token is not None:
            on_child.reset(token)
        if opened is not None:
            _close(opened)


def running_behind(directory, state, entries):
    return _running(directory, "behind", lambda saved: any(
        _same_delivery(saved, _delivery(state, *entry)) for entry in entries))


@_optional()
def running_worker(run_dir, state):
    """The current slot's command and start, Waiting, or SUSPENDED."""
    if not (current := _worker(state)):
        return

    def matches(saved):
        if not _same(saved, current):
            return False
        stat = host.proc_stat(current["pid"])
        # A paused owner can still have work running remotely. _check tests
        # suspension on the command itself when it runs here.
        return (stat and not stat.exited
                and stat.start == current["ticks"] and host.boot_id() == current["boot"])

    return _running(run_dir, "worker", matches)


@_optional()
def running(directory, state):
    """The current command's reason and start, or SUSPENDED, if still parked."""
    if ("land" in state["waiting_on"] or state.get("merged")
            or (state.get("review") or {}).get("verdict") != "PASS"):
        return
    return _running(directory, "landing", lambda saved:
                    saved == _attempt(state) and not record.process_active(state))


@_optional()
def _running(directory, kind, matches):
    reports = activity.current(directory)
    while reports:
        check, stale = _check(reports, kind, matches)
        # A sibling may have started before the last executing child exited.
        if not stale or (current := activity.current(directory)) == reports:
            return check
        reports = current


@_optional()
def _ready(scratch):
    # Never open a reported file or follow links, even under a real run.
    match = re.fullmatch(r"([a-zA-Z0-9][a-zA-Z0-9._-]*)/(tmp[a-z0-9_]{8})", scratch)
    if not match:
        return
    run, folder = match.groups()
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as opened:
        parent = os.open(config.RUNS / run, flags)
        opened.callback(os.close, parent)
        directory = os.open(folder, flags, dir_fd=parent)
        opened.callback(os.close, directory)
        info = os.stat(box.PROCESSES, dir_fd=directory, follow_symlinks=False)
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return info.st_mtime


def _began(boxes, index, started):
    if not isinstance(boxes, (list, tuple)) or index >= len(boxes):
        return
    scratch = boxes[index]
    if scratch is None:    # plain argv alongside a supervised piece
        return started
    ready = look.once(("box", scratch), lambda: _ready(scratch))
    if ready is not None:
        # A coarse filesystem clock can precede launch, or disagree with the display clock.
        return ready if started <= ready <= activity.time.time() else started


def _check(reports, kind, matches):
    suspended, waiting, stale = None, None, False
    for work in reports:
        info = work.identity
        if work.kind != kind or not matches(info.get("attempt")):
            continue
        # A lander already running at upgrade still reports a single local child.
        local = info.get("child"), info.get("birth"), None, work.started_at
        children = info.get("children", (local,) if kind == "landing" else ())
        retries = info.get("retries")
        if not isinstance(children, (list, tuple)):
            children = ()
        for index, item in enumerate(children):
            if not isinstance(item, (list, tuple)) or len(item) != 4:
                continue
            pid, birth, place, started = item
            if (type(pid) is not int or pid <= 0 or type(birth) is not int
                    or place is not None and not isinstance(place, str)
                    or not record.finite_number(started) or started < 0):
                continue
            with _optional():
                if not place and "boxes" in info:
                    started = _began(info["boxes"], index, started)
                child = host.proc_stat(pid)
                earliest = 0 if "children" in info else birth
                if not child or child.exited or not earliest <= child.start <= birth:
                    stale = True
                    continue
                if started is None:
                    continue
                # After remote admission the local PID is only the ssh client.
                if not place and (child.state in ("T", "t") or host.frozen_cgroup(pid)):
                    suspended = SUSPENDED
                    continue
                reason = "isolating a failure" if info.get("isolating") else "running tests"
                if isinstance(retries, (list, tuple)) and any(type(p) is int and p == pid for p in retries):
                    reason = "retrying tests"
                return (f"{reason} on {history.machine_name(place)}", started), False
        since = info.get("waiting")
        if record.finite_number(since) and since >= 0 and (waiting is None or since < waiting.since):
            waiting = Waiting(since)
    if waiting is not None:
        return waiting, stale
    return suspended, stale
