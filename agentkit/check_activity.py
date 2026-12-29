"""Show live landing commands on every parked run sharing their answer.

The check thread prepares the mappings outside history and the gate clock. Birth
ticks suffice within a live mapping (it cannot survive a reboot), and exit
invalidates even a report we couldn't replace.
"""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from itertools import islice
import threading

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
    # Keep a bounded set of witnesses in the prepared page even on a large host.
    # As they finish, others take their place. Readers can skip an exit immediately.
    _WINDOW = 8

    def __init__(self, reports):
        self.reports = reports
        self.live = {}
        self.lock = threading.Lock()
        self.pending = None

    @_optional()
    def __call__(self, pid, piece=None, place=None):
        started = activity.time.time()
        child = host.proc_stat(pid)
        if child and not child.exited:
            entry = pid, child.start, place, started
            if piece is None:
                self._show((entry,))
            else:
                self._update(piece, entry)

    @_optional()
    def finished(self, piece):
        self._update(piece, None)

    def _show(self, children):
        for show in self.reports:
            with _optional():
                show(children=children)

    def _update(self, piece, child):
        # A sibling never waits for display I/O. The writer picks up any
        # intervening spawns so an older snapshot cannot overwrite a newer one.
        with self.lock:
            if child:
                self.live[piece] = child
            elif self.live.pop(piece, None) is None or len(self.live) < self._WINDOW:
                return
            writing = self.pending is not None
            self.pending = children = tuple(islice(self.live.values(), self._WINDOW))
            if writing:
                return
        while True:
            self._show(children)
            with self.lock:
                if self.pending is children:
                    self.pending = None
                    return
                children = self.pending


@_optional()
def _close(report):
    # One failed cleanup must never replace a stop from another member.
    report.close()


@contextmanager
def prepare(members):
    opened = token = None
    try:
        with _optional():
            opened, reports = ExitStack(), []
            for directory, state in members:
                with _optional():
                    report = ExitStack()
                    opened.callback(_close, report)
                    progress = activity.progress(directory, "landing", clear_on_error=False,
                                                 attempt=_attempt(state))
                    reports.append(report.enter_context(progress))
            token = on_child.set(_Children(reports) if reports else None)
        yield
    finally:
        if token is not None:
            on_child.reset(token)
        if opened is not None:
            _close(opened)


@_optional()
def running(directory, state):
    """The current command's reason and start, if this attempt is still parked."""
    if ("land" in state["waiting_on"] or state.get("merged")
            or (state.get("review") or {}).get("verdict") != "PASS"):
        return
    for work in activity.current(directory):
        info = work.identity
        if work.kind != "landing" or info.get("attempt") != _attempt(state):
            continue
        if record.process_active(state):
            return
        for pid, birth, place, started in info.get("children", ()):
            if (type(pid) is not int or pid <= 0 or type(birth) is not int
                    or place is not None and not isinstance(place, str)
                    or not record.finite_number(started) or started < 0):
                continue
            child = host.proc_stat(pid)
            if child and not child.exited and child.start == birth:
                return f"running tests on {history.machine_name(place)}", started
