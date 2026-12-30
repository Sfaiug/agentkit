"""Task squares for an attached seat, read in a disposable fork of the looker."""

import os
from pathlib import Path
import stat
import time

from . import config, gitcall, look, menu, open_runs, parsed, record, transitions


def _owner(state, resolved):
    try:
        return transitions.launched_session(state, resolved)
    except gitcall.Stopped:
        raise
    except config.Error as error:
        if isinstance(error.__cause__, OSError):
            raise
        # A broken rename chain belongs to no seat.
        resolved[transitions.launched_name(state)] = None


def _regular(path):
    # Checking before open leaves a race with a pipe replacing the record.
    with open(path, opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            return None, None, False
        return parsed.measure(file.fileno, lambda: record._parsed(file.read()))


def _fresh(name, resolved):
    # The fork predates our turn to redraw. Only another seat's resting records
    # can be left alone. A normal Reader.read also drops runs on transient errors.
    held = menu._RUN_RECORDS
    reader = held.reader if held is not None else open_runs.Reader()
    for path in record.run_paths(config.RUNS, strict=True):
        directory = reader.listed.get(path)
        if directory is None:
            directory = Path(path)
        elif directory not in reader.open and (before := reader.found.get(directory)):
            if _owner(before[0], resolved) != name:
                continue
        try:
            state = parsed.read(directory / "run.json", record._state, from_open=_regular)
        except OSError as error:
            if error.errno not in record.GONE:
                raise
            continue
        except (ValueError, RecursionError):
            continue
        if state is not None:
            yield directory, state


def _task(directory, state, now, paths):
    try:
        # A damaged retry must not take precedence over a valid health check,
        # nor a damaged health check appear once a retry is no longer due.
        if "error_retry_at" in state and not open_runs.has_retry(state):
            state = dict(state, error_retry_at=None)
        if state.get("health") and not open_runs.has_health_check(state):
            state = dict(state, health=None)
        if menu.attended(state, paths):
            return menu.task_projection(state, now=now, run_dir=directory)
    except (ValueError, TypeError, LookupError, AttributeError, OverflowError, RecursionError):
        return None     # A damaged sibling must not hide a good task.


@look.one_look()
def _project(records, resolved, only=None):
    try:
        # A run can finish during the scan. Its finish must not look like the future.
        records = list(records)
        now, paths, groups = time.time(), {}, {}
        for directory, state in records:
            name = _owner(state, resolved)
            if name is None or (only is not None and name != only):
                continue
            if (task := _task(directory, state, now, paths)) is not None:
                groups.setdefault(name, []).append(task)
        return {name: menu.ordered_tasks(tasks) for name, tasks in groups.items()}
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return None


def by_seat(records):
    """Tasks by current seat name from the looker's open records, or None on a failed read."""
    return _project(records, {})


def read(name):
    """This seat's current tasks, or None to leave its bar alone and try again."""
    resolved = {}
    groups = _project(_fresh(name, resolved), resolved, name)
    return None if groups is None else groups.get(name, [])
