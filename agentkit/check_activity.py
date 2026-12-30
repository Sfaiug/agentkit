"""Show live landing commands on every parked run sharing their answer.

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

from . import activity, gitcall, history, host, record

on_child = ContextVar("on_child", default=None)


@contextmanager
def _optional():
    try:
        yield
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        pass


def _attempt(state):
    wait, review = state["waiting_on"], state.get("review") or {}
    owner = ("run_id", "pid", "process_identity", "started_at", "finished_at", "interrupted_at")
    revision = ("head_sha", "tree_sha", "passed_head_sha", "reviewed_head_sha")
    return {"line": wait["line"], "joined": wait["joined"],
            **{key: state.get(key) for key in owner},
            **{key: review.get(key) for key in revision}}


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


@contextmanager
def prepare(members, *, isolating=False):
    opened = token = children = None
    try:
        with _optional():
            opened, reports = ExitStack(), []
            for directory, state in members:
                with _optional():
                    report = ExitStack()
                    opened.callback(_close, report)
                    progress = activity.progress(directory, "landing", clear_on_error=False,
                                                 attempt=_attempt(state), isolating=isolating)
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


def _reports(directory):
    # All the children we saw can exit during validation after a sibling started.
    previous = []
    while (current := activity.current(directory)) != previous:
        yield from current
        previous = current


@_optional()
def running(directory, state):
    """The current command's reason and start, if this attempt is still parked."""
    if ("land" in state["waiting_on"] or state.get("merged")
            or (state.get("review") or {}).get("verdict") != "PASS"):
        return
    for work in _reports(directory):
        info = work.identity
        if work.kind != "landing" or info.get("attempt") != _attempt(state):
            continue
        if record.process_active(state):
            return
        # A lander already running at upgrade still reports a single local child.
        local = info.get("child"), info.get("birth"), None, work.started_at
        for pid, birth, place, started in info.get("children", (local,)):
            if (type(pid) is not int or pid <= 0 or type(birth) is not int
                    or place is not None and not isinstance(place, str)
                    or not record.finite_number(started) or started < 0):
                continue
            child = host.proc_stat(pid)
            earliest = 0 if "children" in info else birth
            if child and not child.exited and earliest <= child.start <= birth:
                reason = "isolating a failure" if info.get("isolating") else "running tests"
                if pid in info.get("retries", ()):
                    reason = "retrying tests"
                return f"{reason} on {history.machine_name(place)}", started
