"""Show live landing commands on every parked run sharing their answer.

The check thread prepares the mappings outside history and the gate clock. Birth
ticks suffice within a live mapping (it cannot survive a reboot), and exit
invalidates even a report we couldn't replace.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from queue import SimpleQueue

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

    @_optional()
    def __call__(self, pid, piece=None, place=None):
        started = activity.time.time()
        child = host.proc_stat(pid)
        if child and not child.exited:
            self.updates.put((piece, (pid, child.start, place, started)))

    @_optional()
    def finished(self, piece):
        self.updates.put((piece, None))

    def write(self, reports):
        live = {}
        while update := self.updates.get():
            piece, child = update
            live.pop(None, None)    # an unsplit command ends before any other starts
            if child is None:
                live.pop(piece, None)
            else:
                live[piece] = child
            # Catch up with concurrent launches before encoding one snapshot.
            if not live or not self.updates.empty():
                continue
            children = tuple(live.values())
            for show in reports:
                with _optional():
                    show(children=children)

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
            children = opened.enter_context(_Children().reporting(reports)) if reports else None
            token = on_child.set(children)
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
