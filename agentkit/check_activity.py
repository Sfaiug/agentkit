"""Show a worker's checks and live landing commands on every run sharing their answer.

The check thread prepares the mappings outside history and the gate clock. Only the
display needs each child's birth ticks. They suffice within a live mapping
(it cannot survive a reboot), and exit invalidates even a report we couldn't replace.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from functools import partial
import hashlib
import os
from queue import Empty, SimpleQueue
import re
import stat
import threading
import time

from . import (activity, behind, box, config, gitcall, handback, history, host, look, machines,
               piece_activity, record, terminal)

on_child = ContextVar("on_child", default=None)
SUSPENDED = ()    # Only an executing command gives running() a truthy (reason, start).
_WAITS = {"busy": "tests busy, waiting to retry", "setup": "waiting for machine setup"}


class Waiting:
    """Only execution is truthy."""
    def __init__(self, since, reason=None):
        self.since, self.reason = since, reason

    def __bool__(self):
        return False


class Joining(Waiting):
    """The model returned and the worker is waiting for the checks' results."""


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
    if (not birth or state.get("state") != "running" or state.get("finished_at") is not None
            or state.get("slot_waiting") or state.get("launch_pending") or birth[0] <= 0 or birth[2] < 0):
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


def _thread_children(owner, thread):
    if not all(type(n) is int and n > 0 for n in (owner, thread)):
        return ()
    children = host.PROC / str(owner) / "task" / str(thread) / "children"
    # Linux terminates each PID with a space. Ignore a truncated final PID.
    return map(int, children.read_bytes().split(b" ")[:-1])


@_optional()
def _launched(launcher, earliest):
    # The thread can already have helpers, or be running git by the time a
    # reader gets here. Only this bwrap argv includes this box's fresh paths.
    owner, thread, digest = launcher
    for pid in _thread_children(owner, thread):
        with _optional():
            child = host.proc_stat(pid)
            if (not child or child.exited or child.ppid != owner or child.session != pid
                    or child.start < earliest):
                continue
            argv = (host.PROC / str(pid) / "cmdline").read_bytes()
            if hashlib.sha256(argv).hexdigest() == digest:
                return pid, child.start


def _process(pid, birth, earliest=0):
    if isinstance(pid, (list, tuple)):
        # Until Popen returns we have a launcher and a lower bound on birth.
        # The PID callback instead gives an upper bound, before the child can be reaped.
        if not (match := _launched(pid, birth)):
            return
        # Check the same birth again after reading the command.
        pid, birth = match
        earliest = birth
    child = host.proc_stat(pid)
    if child and not child.exited and earliest <= child.start <= birth:
        return pid, child


def _paused(place, process):
    # After remote admission the local PID is only the ssh client.
    pid, child = process
    return not place and (child.state in ("T", "t") or host.frozen_cgroup(pid))


def _overlap(live, since):
    """Keep the start only on pieces that can carry it to the next handoff."""
    groups = {}
    for piece, (child, retry, _) in live.items():
        groups.setdefault((child[2], retry), []).append(piece)
    pending = set()
    for pieces in groups.values():
        if len(pieces) < 2:
            continue
        # Check liveness after all the touches. The first command could
        # exit while we look for a later box's readiness.
        started = {}
        for piece in pieces:
            child, _, scratch = live[piece]
            with _optional():
                started[piece] = _began(scratch, child[3])
        active, building = {}, []
        for piece, began in started.items():
            previous = since.pop(piece, None)
            (pid, birth, place, _), _, scratch = live[piece]
            with _optional():
                if began is None and isinstance(pid, tuple):
                    # The child may not exist yet. Watch for its supervisor's touch.
                    building.append(scratch)
                    continue
                process = _process(pid, birth)
                if not process or _paused(place, process):
                    continue
                if began is None:
                    building.append(scratch)
                else:
                    active[piece] = began if previous is None else previous
        if active:
            since.update(dict.fromkeys(active, min(active.values())))
        # A pause or exit can precede finished(). Only share the interval
        # once we see the commands running together, in either launch order.
        if len(active) + len(building) > 1:
            pending.update(building)
    return pending


class _Children:
    """A slow report must never hold up a pipe, a watchdog or another launch."""

    def __init__(self, admission=False):
        self.updates = SimpleQueue()
        self.admission = admission
        self.spawned = {}
        self.members = []

    @_optional()
    def bind(self, piece=None, place=None, *, retry=False):
        callback = partial(self, piece=piece, place=place, retry=retry)
        if not place and not self.admission:
            callback.launching = partial(self._launching, piece, retry)
        return callback

    def _launching(self, piece, retry, argv):
        if (report := box.current_report.get()) and argv[0] == "bwrap" and str(report) in argv:
            digest = hashlib.sha256(b"\0".join(map(os.fsencode, argv)) + b"\0").hexdigest()
            launcher = os.getpid(), threading.get_native_id(), digest
            self._publish(launcher, _tick(), piece, None, retry)

    @_optional()
    def wait(self, piece):
        @_optional()
        def queued():
            # The watchdog can reap the client before we drain its admission notice.
            # Even another child of ours could have its PID by then.
            self.spawned[piece] = _tick()
            self.blocked(piece)
        return queued

    @_optional()
    def blocked(self, key):
        since = activity.time.time()
        if record.finite_number(since):
            self.updates.put((key, Waiting(since)))

    def _exited(self, pid):
        return _exited(pid, self.admission)

    @_optional()
    def __call__(self, pid, piece=None, place=None, retry=False):
        # Leave birth checks off the launch thread.
        waited = self.spawned.pop(piece, None)
        tick = _tick() if waited is None else waited
        if self._exited(pid):
            if self.admission or waited is not None:
                self.finished(piece)
            return
        self._publish(pid, tick, piece, place, retry)

    def _publish(self, pid, tick, piece, place, retry):
        child = pid, tick, place, activity.time.time()
        report = None if place else box.current_report.get()
        # worker.boxed uses record.scratch under the run holding the log, which
        # can be a different run from every member sharing this check.
        scratch = report and f"{report.parent.parent.name}/{report.parent.name}"
        self.updates.put((piece, (child, retry, scratch)))

    @_optional()
    def finished(self, piece):
        self.spawned.pop(piece, None)
        self.updates.put((piece, None))

    def _changes(self):
        live, queued, since = {}, {}, {}
        pending = set()
        while True:
            # Two supervisors can both touch and one disappear between notices.
            try:
                update = self.updates.get(timeout=.1 if pending else None)
            except Empty:
                with look.one_look():
                    if not any(_touch(scratch) is not None for scratch in pending):
                        continue
                    pending = _overlap(live, since)
                yield live, queued, since
                continue
            if update is None:
                return
            piece, launch = update
            if isinstance(launch, Waiting):
                if piece not in live:
                    queued.setdefault(piece, launch.since)
                yield live, queued, since
                continue
            queued.pop(piece, None)
            if launch is not None:
                child, retry, scratch = launch
                if scratch and piece in live and live[piece][2] == scratch:
                    # Learning the PID doesn't restart the box or its overlap.
                    launch = (*child[:3], live[piece][0][3]), retry, scratch
                else:
                    # An unsplit command never overlaps another command.
                    if piece is None or None in live:
                        live.clear()
                        since.clear()
                    since.pop(piece, None)
                live[piece] = launch
                pending = _overlap(live, since)
            elif piece in live:
                del live[piece]
                since.pop(piece, None)
                if pending:
                    pending = _overlap(live, since)
            yield live, queued, since

    def write(self, reports):
        shown_wait = False
        for live, queued, since in self._changes():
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
                if since:
                    fields["since"] = tuple(since.get(piece) for piece in live)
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


class Placement:
    """Keep a split's wait across polls. Never do display I/O under a scheduler lock."""
    def __init__(self, publish):
        self.publish, self.waiting = publish, False

    @_optional()
    def __call__(self, waiting):
        if self.publish and self.waiting != waiting:
            self.waiting = waiting
            if waiting:
                self.publish.blocked(self)
            else:
                self.publish.finished(self)


@_optional()
def _close(report):
    # One failed cleanup must never replace a stop from another member.
    report.close()


def _open(opened, scope):
    report = ExitStack()
    opened.callback(_close, report)
    return report.enter_context(scope)


@contextmanager
def waiting(reason=None):
    """Publish a blocking wait before the first poll, independently of any live pieces."""
    opened = None
    try:
        with _optional():
            if children := on_child.get():
                opened, since = ExitStack(), activity.time.time()
                for directory, kind, attempt in children.members:
                    with _optional():
                        _open(opened, activity.scope(directory, kind, attempt=attempt,
                                                     waiting=since, reason=reason))
        yield
    finally:
        if opened is not None:
            _close(opened)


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


def _current_worker(run_dir):
    state = worker_state(run_dir)
    if state and handback._birth(state) == handback._birth(record.process_owner()):
        return _worker(state)


def _own_worker(run_dir, state):
    attempt = _worker(state)
    if attempt and _same(_current_worker(run_dir), attempt):
        return attempt


def prepare_worker(run_dir, snapshot):
    return prepare([(run_dir, snapshot)], kind="worker",
                   identify=partial(_own_worker, run_dir), admission=True)


@contextmanager
def joining(run_dir):
    """A reviewer can regain its slot after speculative checks finish. Date the join in its own slot."""
    opened = ExitStack()
    try:
        with _optional():
            if attempt := _current_worker(run_dir):
                opened.enter_context(activity.scope(run_dir, "worker", attempt=attempt, joining=True))
        yield
    finally:
        _close(opened)


@contextmanager
def worker_box(run_dir, snapshot, retry, *, concurrent=False):
    """Each local piece owns its scope before launch, outside the watchdog."""
    opened = ExitStack()
    try:
        with _optional():
            report = box.current_report.get()
            if report and (attempt := _own_worker(run_dir, snapshot)):
                opened.enter_context(activity.scope(
                    run_dir, "worker", attempt=attempt, retry=retry, concurrent=concurrent,
                    launcher=threading.get_native_id(), report=str(report)))
        yield
    finally:
        _close(opened)


@contextmanager
def worker_command(run_dir, snapshot, place, *, wait=False, retry=False):
    """Publish one remote worker command without a writer thread."""
    opened = on_child = on_wait = None
    try:
        with _optional():
            if attempt := _own_worker(run_dir, snapshot):
                opened = ExitStack()
                show = opened.enter_context(activity.progress(run_dir, "worker", attempt=attempt))
                # Only a round waits for its pieces. A chosen test can overlap a model.
                if wait:
                    show(waiting=activity.time.time())
                    show_child = show.bind("children", retry=retry)
                else:
                    def show_child(children):
                        show(children=children)
                spawned = None

                @_optional()
                def on_wait():
                    nonlocal spawned
                    spawned = _tick()

                @_optional()
                def on_child(pid):
                    if wait and spawned is None:    # plain ssh launch, no admission protocol
                        return
                    tick = _tick() if spawned is None else spawned
                    if not _exited(pid, admission=True):
                        show_child(((pid, tick, place, activity.time.time()),))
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
            opened, reports, group = ExitStack(), [], _Children(admission)
            for directory, state in members:
                with _optional():
                    if not (attempt := identify(state)):
                        continue
                    group.members.append((directory, kind, attempt))
                    progress = activity.progress(directory, kind, clear_on_error=admission,
                                                 attempt=attempt, isolating=isolating)
                    reports.append(_open(opened, progress))
            children = opened.enter_context(group.reporting(reports)) if reports else None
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
        # A sibling may have started before the last command finished.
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
    return _ready_time(config.RUNS / run, folder)


def _ready_time(root, folder):
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as opened:
        parent = os.open(root, flags)
        opened.callback(os.close, parent)
        directory = os.open(folder, flags, dir_fd=parent)
        opened.callback(os.close, directory)
        info = os.stat(box.PROCESSES, dir_fd=directory, follow_symlinks=False)
    # The supervisor touches the file at readiness and fills it before exiting.
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_size:
        return info.st_mtime


def _touch(scratch):
    return look.once(("box", scratch), lambda: _ready(scratch))


def _began(scratch, started):
    if scratch is None:    # plain argv alongside a supervised piece
        return started
    return _start_time(_touch(scratch), started)


def _start_time(ready, started):
    if ready is not None:
        # A coarse filesystem clock can precede launch, or disagree with the display clock.
        return ready if started <= ready <= activity.time.time() else started


@_optional()
def _local_child(work):
    # A late read can find the launcher already running another piece. Only
    # this box's bwrap carries the supervisor's unique scratch path.
    info = work.identity
    owner, thread = info["attempt"]["pid"], info["launcher"]
    for pid in _thread_children(owner, thread):
        with _optional():
            child = host.proc_stat(pid)
            if not child or child.exited or child.ppid != owner:
                continue
            argv = (host.PROC / str(pid) / "cmdline").read_bytes().split(b"\0")
            if argv[0] != b"bwrap":
                continue
            report = os.fsdecode(argv[argv.index(b"--") + 5])
            if report != info["report"] or os.path.basename(report) != box.PROCESSES:
                continue
            root, folder = os.path.split(os.path.dirname(report))
            if (ready := _ready_time(root, folder)) is not None:
                return pid, child.start, None, _start_time(ready, work.started_at)


def _at(values, index):
    if isinstance(values, (list, tuple)) and index < len(values):
        return values[index]


def _machine(place):
    if not place:
        return history.machine_name(), None

    def read():
        with _optional():
            shown = machines.label(place)
            if machines._usable_text(shown):
                probe = machines._said_host(machines._label_record(), place)
                return shown, probe if machines._usable_text(probe) else None
        return place, None    # A missing name cannot hide an admitted command.

    with look.one_look():
        return look.once((_machine, place), read)


class _Check(tuple):
    """Keep the address until we know which machines are active together."""

    def __new__(cls, action, started, place):
        shown, probe = _machine(place)
        prefix = f"{action} on "
        check = super().__new__(cls, (prefix + shown, started))
        check.machine = prefix, place, shown, probe
        return check


@_optional()
def distinguish(tasks):
    """Only a shared probe host proves that two addresses can share a label."""
    busy, taken = {}, set()
    for task in tasks:
        if not (machine := getattr(task, "machine", None)):
            continue
        prefix, place, shown, probe = machine
        label = terminal.plain(shown).casefold()
        if not place:
            taken.add(label)
            continue
        identity = ("host", probe) if probe else ("address", place)
        peers = busy.setdefault(label, {})
        peers.setdefault(identity, []).append((place, prefix, task))

    # Reserve all unique labels before assigning addresses in a stable order.
    remote = {}
    for label, peers in busy.items():
        if len(peers) == 1 and label not in taken:
            taken.add(label)
            continue
        for group in peers.values():
            remote[min(row[0] for row in group)] = group
    for place, group in sorted(remote.items()):
        shown, number = place, 1
        while (key := terminal.plain(shown).casefold()) in taken:
            shown = f"{place} (remote)" if number == 1 else f"{place} (remote {number})"
            number += 1
        taken.add(key)
        for _, prefix, task in group:
            task.reason = prefix + shown


def _check(reports, kind, matches):
    suspended, waiting, joining, stale = None, None, None, False
    best = None
    for work in reports:
        info = work.identity
        if work.kind != kind or not matches(info.get("attempt")):
            continue
        if kind == "worker" and info.get("joining") is True:
            joining = Joining(work.started_at)
            continue
        # A lander already running at upgrade still reports a single local child.
        local = info.get("child"), info.get("birth"), None, work.started_at
        children = info.get("children", (local,) if kind == "landing" else ())
        retries = info.get("retries")
        if kind == "worker" and "launcher" in info:
            if not (child := _local_child(work)):
                stale = True
                continue
            children = (child,)
        if not isinstance(children, (list, tuple)):
            children = ()
        for index, item in enumerate(children):
            if not isinstance(item, (list, tuple)) or len(item) != 4:
                continue
            pid, birth, place, started = item
            boxes = info.get("boxes")
            if isinstance(pid, (list, tuple)):
                if place or not _at(boxes, index):
                    continue
            elif type(pid) is not int or pid <= 0:
                continue
            if (type(birth) is not int
                    or place is not None and not isinstance(place, str)
                    or not record.finite_number(started) or started < 0):
                continue
            with _optional():
                if not place and "boxes" in info:
                    if not isinstance(boxes, (list, tuple)) or index >= len(boxes):
                        continue
                    started = _began(boxes[index], started)
                process = started is not None and _process(pid, birth, 0 if "children" in info else birth)
                if not process:
                    stale = True
                    continue
                if _paused(place, process):
                    # A paused check says nothing about a reviewer working alongside it.
                    if not info.get("concurrent"):
                        suspended = SUSPENDED
                    continue
                since = _at(info.get("since"), index)
                if record.finite_number(since) and 0 <= since <= started:
                    started = since
                reason = "isolating a failure" if info.get("isolating") else "running tests"
                if (kind == "worker" and info.get("retry") or isinstance(retries, (list, tuple))
                        and any(type(p) is type(pid) and p == pid for p in retries)):
                    reason = "retrying tests"
                return _Check(reason, started, place), False
        since = info.get("waiting")
        if record.finite_number(since) and since >= 0:
            # The checker's blocking wait can begin before the piece writer clears placement.
            order = ("reason" not in info, since)
            if best is None or order < best:
                best = order
                reason = info.get("reason")
                waiting = Waiting(since, _WAITS.get(reason) if isinstance(reason, str) else None)
    if waiting is not None:
        return waiting, stale
    if joining is not None:
        return joining, stale
    return suspended, stale
