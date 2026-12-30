"""Show live landing commands on every run sharing their answer.

The check thread prepares the mappings outside history and the gate clock. Only the
display needs each child's birth ticks. They suffice within a live mapping
(it cannot survive a reboot), and exit invalidates even a report we couldn't replace.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from functools import partial
import os
from queue import SimpleQueue
import time

from . import activity, behind, gitcall, history, host, look, machines, record, terminal

on_child = ContextVar("on_child", default=None)
SUSPENDED = ()    # Only an executing command gives running() a truthy (reason, start).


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


class _Children:
    """A slow report must never hold up a pipe, a watchdog or another launch."""

    def __init__(self):
        self.updates = SimpleQueue()
        self.executed = set()

    @_optional()
    def bind(self, piece=None, place=None, *, retry=False, share=None):
        return partial(self, piece=piece, place=place, retry=retry or share in self.executed)

    @_optional()
    def __call__(self, pid, piece=None, place=None, retry=False):
        # Popen still owns this PID. Any reuse must be born after this point.
        # Leave /proc to the reader so the writer takes no launch descriptors.
        tick = int(time.clock_gettime(time.CLOCK_BOOTTIME) * os.sysconf("SC_CLK_TCK"))
        with suppress(ChildProcessError):
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                return
        child = pid, tick, place, activity.time.time()
        self.updates.put((piece, (child, retry)))

    @_optional()
    def finished(self, piece, executed=None):
        self.updates.put((piece, None))
        if executed is not None:
            self.executed.add(executed)

    def write(self, reports):
        live = {}
        while update := self.updates.get():
            piece, launch = update
            live.pop(None, None)    # an unsplit command ends before any other starts
            if launch is None:
                live.pop(piece, None)
            else:
                live[piece] = launch
            # Catch up with concurrent launches before encoding one snapshot.
            if not live or not self.updates.empty():
                continue
            children = tuple(child for child, _ in live.values())
            retries = tuple(child[0] for child, retry in live.values() if retry)
            for show in reports:
                with _optional():
                    show(children=children, retries=retries)

    @contextmanager
    def reporting(self, reports):
        with ThreadPoolExecutor(1) as pool:
            try:
                writer = pool.submit(self.write, reports)
                yield self
            finally:
                self.updates.put(None)
            writer.result()    # a stop must reach the checker, even at shutdown


@_optional()
def _close(report):
    # One failed cleanup must never replace a stop from another member.
    report.close()


def _delivery(state, line, commit, at):
    return {**_owner(state), "line": line, "commit": commit, "at": at,
            "delivery_sha": state.get("delivery_sha"), "merge_sha": state.get("merge_sha")}


def _same_delivery(saved, state, entry):
    if not isinstance(saved, dict):
        return False
    current = _delivery(state, *entry)
    # The receipt precedes the merged record, the worker's ending and the health follower's SHA.
    if saved.get("delivery_sha") is None and current["delivery_sha"] == current["head_sha"]:
        current["delivery_sha"] = None
    if saved.get("finished_at") is None and record.finite_number(current["finished_at"]):
        current["finished_at"] = None
    if saved.get("merge_sha") is None and isinstance(current["merge_sha"], str):
        current["merge_sha"] = None
    return saved == current and all(type(saved[k]) is type(v) for k, v in current.items())


def prepare_behind(runs, left, *, isolating=False):
    # Use the same snapshots for the check and its investigation, even after a resume.
    owed = {}
    with _optional():
        owed.update((merge["run"], merge) for merge in left)

    def delivery(state):
        line = state["waiting_on"]["line"]
        if (merge := owed.get(state["run_id"])) and behind.matches(state, line, merge["at"]):
            return _delivery(state, line, merge["commit"], merge["at"])

    return prepare(runs, isolating=isolating, kind="behind", identify=delivery)


@contextmanager
def prepare(members, *, isolating=False, kind="landing", identify=_attempt):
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
                    progress = activity.progress(directory, kind, clear_on_error=False,
                                                 attempt=attempt, isolating=isolating)
                    reports.append(report.enter_context(progress))
            children = opened.enter_context(_Children().reporting(reports)) if reports else None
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
        _same_delivery(saved, state, entry) for entry in entries))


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


def _machine(place):
    if not place:
        return history.machine_name(), None

    def label():
        with _optional():
            return machines.helper_label(place)
        return place, None    # A bad machine record cannot hide an admitted check.

    return look.once((_machine, place), label)


class _Check(tuple):
    """Keep the machine behind a reason until all checks on this bar are known."""

    def __new__(cls, action, started, place):
        shown, host = _machine(place)
        prefix = f"{action} on "
        check = super().__new__(cls, (prefix + shown, started))
        check.machine = prefix, place or "", terminal.plain(shown).casefold(), host
        return check


def distinguish(tasks):
    """Only different active hosts competing for the same visible name need addresses."""
    busy = {}
    for task in tasks:
        if machine := getattr(task, "machine", None):
            prefix, place, shown, host = machine
            identity = (host, None if host else place)
            busy.setdefault(shown, {}).setdefault(identity, []).append((task, prefix, place))
    taken = set(busy)
    for hosts in busy.values():
        if len(hosts) < 2:
            continue
        for group in hosts.values():
            place = min(place for _, _, place in group)
            if not place:
                continue
            name = place
            number = 1
            while (key := terminal.plain(name).casefold()) in taken:
                name = f"{place} (remote)" if number == 1 else f"{place} (remote {number})"
                number += 1
            taken.add(key)
            for task, prefix, _ in group:
                task.reason = prefix + name


def _check(reports, kind, matches):
    suspended, stale = None, False
    for work in reports:
        info = work.identity
        if work.kind != kind or not matches(info.get("attempt")):
            continue
        # A lander already running at upgrade still reports a single local child.
        local = info.get("child"), info.get("birth"), None, work.started_at
        children = info.get("children", (local,) if kind == "landing" else ())
        retries = info.get("retries")
        for item in children if isinstance(children, (list, tuple)) else ():
            if not isinstance(item, (list, tuple)) or len(item) != 4:
                continue
            pid, birth, place, started = item
            if (type(pid) is not int or pid <= 0 or type(birth) is not int
                    or place is not None and not isinstance(place, str)
                    or not record.finite_number(started) or started < 0):
                continue
            with _optional():
                child = host.proc_stat(pid)
                earliest = 0 if "children" in info else birth
                if not child or child.exited or not earliest <= child.start <= birth:
                    stale = True
                    continue
                # After remote admission the local PID is only the ssh client.
                if not place and (child.state in ("T", "t") or host.frozen_cgroup(pid)):
                    suspended = SUSPENDED
                    continue
                reason = "isolating a failure" if info.get("isolating") else "running tests"
                if isinstance(retries, (list, tuple)) and any(type(p) is int and p == pid for p in retries):
                    reason = "retrying tests"
                return _Check(reason, started, place), False
    return suspended, stale
