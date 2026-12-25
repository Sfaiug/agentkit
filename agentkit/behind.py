"""What each landing line owes: its merges no whole suite has passed yet.

Hides the file that keeps them beside the line's others, its lock and its writes: whatever is
killed, a merge stays owed till settled.  Callers owe, ask what is owed since when, and settle.
"""

from contextlib import contextmanager
import fcntl
import json
import time

from . import config


def owe(turn, commit, run):
    """`run` merged ahead of the suite, the target then at `commit` (None: not read); owed once."""
    with _writing(turn) as kept:
        if all(merge["run"] != run for merge in kept):
            kept.append({"commit": commit, "run": run, "at": time.time()})


def owed(turn):
    """The merges the line owes, oldest first: each its `commit`, `run` and since when (`at`)."""
    try:
        return json.loads(turn.with_suffix(".behind").read_text())
    except FileNotFoundError:
        return []


def settle(turn, proven):
    """Drop the merges `proven`, as `owed` gave them; one owed since stays."""
    with _writing(turn) as kept:
        kept[:] = [merge for merge in kept if merge not in proven]


def lines():
    """The name of every line that owes something."""
    return {path.with_suffix(".lock").name for path in config.RUNS.glob(".merge-*.behind")}


@contextmanager
def _writing(turn):
    path = turn.with_suffix(".behind")
    with turn.with_suffix(".behind.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield (kept := owed(turn))
        fresh = path.with_name(path.name + ".new")
        fresh.write_text(json.dumps(kept))
        fresh.replace(path)
        if not kept:
            path.unlink()
