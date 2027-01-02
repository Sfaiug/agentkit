"""What each landing line owes: its merges no whole suite has passed yet.

Hides the file that keeps them beside the line's others, its lock and its writes: whatever is
killed, a merge stays owed till settled.  Callers owe, ask what is owed since when, prove and settle.
"""

from contextlib import contextmanager, suppress
import fcntl
import json
import os
import time

from . import config, look, record

_READ_ERRORS = OSError, ValueError, TypeError, AttributeError, RuntimeError, OverflowError, MemoryError
_LIMIT = 1 << 20    # a line's receipts are small; reject corrupt huge files on display reads


def owe(turn, commit, run):
    """`run` merged ahead of the suite, the target then at `commit` (None: not read); owed once."""
    with _writing(turn) as kept:
        if all(merge["run"] != run for merge in kept):
            kept.append({"commit": commit, "run": run, "at": time.time()})


def owed(turn):
    """The merges the line owes, oldest first: each its `commit`, `run` and since when (`at`),
    `failed_at` for display only, one of the last failure's with the `tests` named then and how
    many `more` (`failed`), and `proven` where only the run is still needed (`prove`)."""
    try:
        return json.loads(turn.with_suffix(".behind").read_text())
    except FileNotFoundError:
        return []


def prove(turn, runs):
    """Mark the merges of `runs` proven, for good: what showed it may age or lose its trust.  They
    stay until every merge is, as their runs may have to carry a later one's check or repair."""
    with _writing(turn) as kept:
        for merge in kept:
            if merge["run"] in runs:
                merge["proven"] = True
        if all(merge.get("proven") for merge in kept):
            kept.clear()


def settle(turn, runs):
    """Drop the merges of `runs` and report whether any unproven merge remains."""
    with _writing(turn) as kept:
        kept[:] = [merge for merge in kept if merge["run"] not in runs]
        return any(not merge.get("proven") for merge in kept)


def failed(turn, attempted, tests=()):
    """Date the retry wait only on receipts still here from this check, with the `tests` it named."""
    # Any path fits, its 4096 bytes escaped, and ten leave most of `_LIMIT` to the receipts.
    kept = [test for test in tests if len(json.dumps(test)) <= 1 << 15][:10]
    named = {"tests": kept, "more": len(tests) - len(kept)} if kept else {}
    now = time.time()
    checked = {(row["run"], row["commit"], row["at"]) for row in attempted}
    with _locked(turn, wait=False) as path:
        rows = read_receipt(path)
        dated = [row for row in rows
                 if row.get("proven", False) is False and _timestamp(row["at"]) and row["at"] <= now
                 and (row["run"], row["commit"], row["at"]) in checked]
        for row in rows:
            row.pop("tests", None)
            row.pop("more", None)
        for row in dated:
            row["failed_at"] = now
        if dated:       # once for them all (`_read_pending`): repeated, hundreds outgrew `_LIMIT`
            dated[-1].update(named)     # it stays while any is owed: they settle together
        if dated and len(data := json.dumps(rows, allow_nan=False)) <= _LIMIT:
            config.replace_config(path, data)


def lines():
    """The name of every line that owes something."""
    return {path.with_suffix(".lock").name for path in record.runs_entries(".merge-", ".behind")}


def _lines(root, fd=None):
    # glob can hide a scan error, caching an empty listing until the directory changes.
    with os.scandir(root if fd is None else fd) as files:
        return [f.name.removesuffix(".behind") + ".lock" for f in files if f.name.endswith(".behind")]


def _timestamp(value):
    return record.finite_number(value) and value >= 0


def matches(state, line, at):
    """Whether the receipt can belong to this delivery, even before its worker records the merge."""
    from . import deliver, land
    started, final = state.get("started_at"), state.get("final_check")
    if state.get("state") == "stopped" or not _timestamp(at):
        return False
    if started is not None and (not _timestamp(started) or started > at):
        return False
    # An on-target retry can still carry an earlier landing's check.
    if (state.get("merged") and state.get("on_target") is not True
            and isinstance(final, dict) and final.get("where") == "landing"):
        return False
    wait = state.get("waiting_on")
    if isinstance(wait, dict) and "line" in wait and wait["line"] != line:
        return False
    if state.get("delivery_origin") is None:
        return True
    with suppress(*_READ_ERRORS):
        if (origin := record.text(state, "delivery_origin")) and record.text(state, "target", "base"):
            return deliver.merge_lock_path(origin, land._upstream(state)).name == line
    return False


def for_run(name, state):
    if (state.get("run_id") == name and (state.get("merged") is True or state.get("on_target") is True)
            and (entries := pending().get(name))):
        return [(line, row) for line, row in entries if matches(state, line, row["at"])]


def read_receipt(path):
    """A line's small JSON file for display, without following a link or waiting on a pipe."""
    from . import waiter
    with config.open_regular(path, nofollow=True) as file:
        raw = file.read(_LIMIT + 1)
    if len(raw) <= _LIMIT:
        return json.loads(raw, object_pairs_hook=waiter._strict)


def _read_pending():
    from . import open_runs
    found, lines = {}, ()
    with suppress(*_READ_ERRORS):
        lines = open_runs.read_listing(_lines)
    for line in lines:
        with suppress(*_READ_ERRORS):
            from . import deliver, prompts
            if not (turn := deliver.saved_turn_path(line)):
                continue
            if not isinstance(rows := read_receipt(turn.with_suffix(".behind")), list):
                continue
            named = next((row for row in rows if isinstance(row, dict) and row.get("tests")), None)
            for row in rows:
                if not isinstance(row, dict) or row.get("proven", False) is not False or "commit" not in row:
                    continue
                run, commit, at = row.get("run"), row["commit"], row.get("at")
                if (isinstance(run, str) and run.strip() and run not in (".", "..")
                        and "/" not in run and "\0" not in run
                        and _timestamp(at) and (commit is None or prompts.commit_sha(commit))):
                    if named and row.get("failed_at") == named.get("failed_at"):
                        row.update(tests=named["tests"], more=named.get("more"))
                    found.setdefault(run, []).append((line, row))
    return found


def pending():
    """Unproven receipts by run id, each with its failure's `tests`, once per display pass.
    Only the listing can outlive a pass."""
    return look.once(("behind pending", config.RUNS), _read_pending)


@contextmanager
def _locked(turn, *, wait=True):
    def nonblocking(name, flags):
        return os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW)

    path = turn.with_suffix(".behind.lock")
    with open(path, "a", opener=None if wait else nonblocking) as lock:
        if not wait:
            config._check_lock(path, os.fstat(lock.fileno()))
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield turn.with_suffix(".behind")


@contextmanager
def _writing(turn):
    with _locked(turn) as path:
        yield (kept := owed(turn))
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(json.dumps(kept))
        fresh.replace(path)
        if not kept:
            path.unlink()
