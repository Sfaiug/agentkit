"""Which runs a read must look at, so that a run long over costs an open screen next to nothing.

A run is open when it has no readable record, its state is not in `record.ENDED`, its record
was written within the hour or too freshly for `parsed` to keep, or it can still show a scheduled
error retry, post-merge suite or live health check; otherwise it is at rest.  A read
looks at the open runs, resolving the paths only of a record that changed, and at the run
directories as one list of strings.  A full read looks at every run again, its paths resolved again
and itself classified again, so a run at rest that moved, or a symlink that did, shows by then.
"""

from concurrent.futures import Future
import errno
import os
from pathlib import Path
import threading
import time

from . import behind, config, gitcall, look, parsed, record, transitions

# The owner's call on 2 Nov 2026, to bring an idle screen near 0.05 cores: the screen re-reads only
# the runs that can change, and a row may show a run at rest stale until the next full read.
WRITTEN = 3600 * 10**9   # ns a record's write keeps its run open: a home writing more ended runs
                         # looks at more on every read, one writing fewer at fewer
SHARE = 0.005            # the part of a core looking at every run spends at most: more runs or a
                         # slower disk space full reads out up to CEILING, and few runs or a faster
                         # one bring them together until every read is a full one
CEILING = 60             # seconds a run at rest is late at most: a full read costing less comes
                         # sooner (SHARE), and one costing more than CEILING * SHARE spends more
                         # CPU rather than show a staler row.  Also how long a screen holds git's
                         # answer about a checkout (`orch.git_dirs`).  Not derived from the machine:
                         # it bounds how stale a row may be, which the machine's speed does not
                         # change


_SCAN_FD = os.scandir in os.supports_fd and hasattr(os, "O_DIRECTORY")


def _scan(path, parse=record.run_paths):
    if _SCAN_FD:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            return parsed.measure(lambda: fd, lambda: parse(path, fd))
        except OSError as exc:
            # scandir duplicates the descriptor. A path scan needs only one.
            if exc.errno not in (errno.EMFILE, errno.ENFILE):
                raise
        finally:
            os.close(fd)
    return parse(path), None, False


class _Listing:
    cpu = 0.0    # only work outside the reader's own thread clock

    def __call__(self, path, parse):
        # A Python signal handler can raise before we store os.open's return value.
        if threading.current_thread() is not threading.main_thread():
            return _scan(path, parse)
        gate, future = threading.Lock(), None

        def scan():
            with gate:
                if future is None:   # interrupted during start
                    return
            began = time.thread_time()
            try:
                future.set_result(_scan(path, parse))
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                self.cpu += time.thread_time() - began

        worker = threading.Thread(target=scan)
        try:
            with gate:
                try:
                    worker.start()
                except RuntimeError as exc:
                    from .run import starved
                    if not starved(exc):
                        raise
                    return parse(path), None, False
                future = Future()
            return future.result()
        finally:
            if future is not None:
                worker.join()


def read_listing(parse, listing=None):
    """Cache only a listing stamped by its open directory, charging all scans to this pass."""
    scan = look.once(_Listing, _Listing)
    return parsed.read(config.RUNS, parse, from_open=listing or (lambda path: scan(path, parse)))


def _listed(full, listing=None):
    """Keep the listing between full reads while the runs directory is unchanged."""
    if full:
        # A link's target can be repaired without touching the runs directory.
        parsed.forget(config.RUNS, record.run_paths)
    try:
        return read_listing(record.run_paths, listing)
    except OSError:
        return []


def _valid_text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _same_record(before, state):
    # A fresh file can be parsed twice. Equal fields can still change type (1 == True),
    # which matters for delivery flags and timestamps.
    return before is state or (before == state and all(
        type(before[key]) is type(value) for key, value in state.items()))


def has_retry(state):
    return state.get("state") == "error" and record.finite_number(state.get("error_retry_at"))


def has_health_check(state):
    health = state.get("health")
    return (state.get("state") != "stopped" and state.get("merged") and not state.get("live_at")
            and isinstance(health, dict) and _valid_text(health.get("command"))
            and _valid_text(state.get("repo")))


def _open(directory, state):
    if state is None or state.get("state") not in record.ENDED:
        return True
    written = parsed.written(directory / "run.json", record._state, state)
    if written is None or time.time_ns() - written < WRITTEN or behind.for_run(directory.name, state):
        return True
    try:
        if has_retry(state) and transitions.going(state):
            return True
        if has_health_check(state):
            from . import watch
            return watch.awaiting_live(state)
    except (record.StopRequested, gitcall.Stopped):
        raise
    except Exception:
        return False
    return False


class Reader:
    """What one process knows of the runs between its reads."""

    def __init__(self):
        self.listed = {}       # the run directories, sorted: each one's Path by its string
        self.found = {}        # those with a readable record: (that record, `attended` of it)
        self.open = set()      # those a read looks at
        self.every, self.shown = [], []       # every run's (directory, record), and `attended`'s
        self.split = None, [], []   # `shown`, those of it at rest at the last full read -- the
                                    # same list until the next, or until one goes or reopens -- and
                                    # the others, in its order: a new tuple every read
                                    # (`menu.Folds`)
        self.due = 0.0         # when the next full read is, on time.monotonic

    @look.one_look()
    def read(self, attended, save):
        """The (directory, record) of each run `attended(record, resolved)` holds, `resolved` being
        this read's, and asked only on a full read or of a record changed since this reader last
        held it; `record.runs()` in its pass answers every run's from it (`look`).  The list is
        the same object while nothing changed, and is never changed in place: only read it.
        `save(looked, went)` is told of the runs looked at and the names of those gone, `went` None
        when every run was looked at."""
        began, full = time.thread_time(), time.monotonic() >= self.due
        listing = _Listing()
        look.keep(_Listing, listing)
        listed, went, moved = _listed(full), [], False
        if listed != list(self.listed):        # the same: a lock file came or went among them
            before, self.listed = self.listed, {}
            for name in listed:
                directory = before.pop(name, None)
                if directory is None:
                    directory = Path(name)
                    self.open.add(directory)
                self.listed[name] = directory
            self.open.difference_update(before.values())
            went = [run.name for run in before.values() if self.found.pop(run, None)]
        looked, resolved = list(self.listed.values()) if full else list(self.open), {}
        reopened = False
        if not full:
            # A receipt missed at the full read can precede the worker saving its merge.
            # Decide from the current record, even if the cached one hadn't merged.
            for name in behind.pending():
                directory = self.listed.get(os.path.join(config.RUNS, name))
                if directory is not None and directory not in self.open:
                    looked.append(directory)
        for directory in looked:
            state, held = record.read_state(directory, nonblocking=True), self.found.get(directory)
            if state is None:
                if self.found.pop(directory, None):
                    went.append(directory.name)
            elif (changed := held is None or not _same_record(held[0], state)) or full:
                show = attended(state, resolved)
                if changed or held[1] != show:
                    self.found[directory], moved = (state, show), True
            active = _open(directory, state)
            if directory not in self.open and (active or self.found.get(directory) is not held):
                reopened = True
            (self.open.add if active else self.open.discard)(directory)
        if moved or went:
            self.every = [(directory, self.found[directory][0])
                          for directory in self.listed.values() if directory in self.found]
            self.shown = [run for run in self.every if self.found[run[0]][1]]
        _, rest, moving = self.split
        if full or reopened:
            rest = [run for run in self.shown if run[0] not in self.open]
        elif went and any(directory not in self.found for directory, _ in rest):
            rest = [run for run in rest if run[0] in self.found]
        if moved or went or full or reopened:
            resting = {directory for directory, _ in rest}
            moving = [run for run in self.shown if run[0] not in resting]
        self.split = self.shown, rest, moving
        save([directory for directory in looked if directory in self.found],
             None if full else went)
        if full:
            cost = time.thread_time() - began + listing.cpu
            self.due = time.monotonic() + min(CEILING, cost / SHARE)
        self.lend()
        return self.shown

    def lend(self):
        """Have `record.runs()` in this pass answer with every run as the last read held it; with
        no read yet (a read's `due` is never 0), it reads for itself."""
        if self.due:
            look.once("runs", lambda: self.every)
