"""Show one local landing command on every parked run sharing its answer.

The check thread prepares the mappings outside history and the gate clock. Only the
unsplit box takes its callback. The child's birth ticks suffice within a live mapping
(it cannot survive a reboot), and exit invalidates even a report we couldn't replace.
"""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar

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


@contextmanager
def prepare(members):
    opened, reports = ExitStack(), []

    @_optional()
    def publish(pid):
        child = host.proc_stat(pid)
        if child and not child.exited:
            for show in reports:
                with _optional():
                    show(child=pid, birth=child.start)

    try:
        for directory, state in members:
            with _optional():
                report = activity.progress(directory, "landing", attempt=_attempt(state))
                reports.append(opened.enter_context(report))
        token = on_child.set(publish if reports else None)
        try:
            yield
        finally:
            on_child.reset(token)
    finally:
        with _optional():
            opened.close()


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
        pid = info.get("child")
        if type(pid) is int and pid > 0 and not record.process_active(state):
            child = host.proc_stat(pid)
            if child and not child.exited and child.start == info.get("birth"):
                return f"running tests on {history.machine_name()}", work.started_at
