"""A launch waiting behind the first in line for a slot, in a process holding next to no memory.

Only the first in line can be admitted, so a run behind it reads just the queue and its receipt.  Its
launch execs into this script (`run.pickup_while_queued`), run as `python3 -I -S`: it imports
nothing of agentkit, so the waiting process holds a few megabytes instead of a whole `ak run`.
It counts its wait in history as it polls, as `gate.count_wait` does, and execs the same launch
back, keeping the pid and so the receipt and its place in line, once it may be first or the
installed agentkit moved.  What both need to know lives here, for ak to import: how history.db
is written (`writing`, `connect`) among it.

    AK_SLOT_WAIT="<began> <monotonic since>" python3 -I -S waiter.py \
        QUEUE DATABASE RUN_ID POLL REPO VERSION LAUNCH...
"""

import contextlib
import fcntl
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import time

# The wait counted up to the exec into the waiter, and back: "<began> <monotonic since>".
SLOT_WAIT_ENV = "AK_SLOT_WAIT"
# Only on the way in. Older senders pass just the two clocks above.
SLOT_LAUNCH_ENV = "AK_SLOT_LAUNCH"
# How far history.db's WAL grows before the tick moves it into the database (`checkpoint`), and
# what a commit beginning it anew cuts its file back to: a file past it holds that much unmoved.
WAL_MAX = 4 * 1024 * 1024
# Ordinary probes divide a poll into five steps. Only a moving line gets more.
PROBE_PARTS = 5
_KEPT = {}      # the history.db this process writes -> its connection there (`_keep`)


def stale_after(place, poll):
    """How old the queue gets before the run at `place` in it counts it again: its first polls
    every poll, and once it stops or dies the run next in line comes back after two, a poll later
    the one behind it, and so on: one comes back to count it, never the whole line.  A line of
    110 coming back at once held the slot lock for minutes and about 3 G of memory, several times
    an hour (28 Oct 2026)."""
    return (1 + place) * poll


def _load(path, parse_int=str, *, nofollow=False, **strict):
    """The JSON in `path`, or None: missing, unreadable, malformed, too deep or no regular file,
    opened without blocking, as a FIFO in its place would hang the waiter or a device never end.
    Its integers stay their digits: one past a float's range or int's digit limit fails only the
    reading of that value, never the whole line."""
    try:
        extra = os.O_NONBLOCK | (os.O_NOFOLLOW if nofollow else 0)
        with open(path, encoding="utf-8", opener=lambda name, flags: os.open(name, flags | extra)) as file:
            if stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return json.load(file, parse_int=parse_int, **strict)
    except (OSError, ValueError, RecursionError):
        pass
    return None


def behind_first(queue, run_id, now, poll):
    """Whether the queue file still has this run waiting behind its first, who alone can be
    admitted, and not yet stale for it (`stale_after`)."""
    return bool(places_ahead(queue, run_id, now, poll))


def places_ahead(queue, run_id, now, poll):
    """How many runs are ahead in a queue fresh enough to skip the admission poll."""
    try:
        saved = _load(queue)
        at, waiting = float(saved["at"]), [str(run_id) for run_id in saved["queue"]]
        place = waiting.index(run_id, 1)
    except (ValueError, KeyError, TypeError):
        return 0
    # A refresh just before open can look future-dated against an earlier clock sample.
    return place if 0 <= now() - at < stale_after(waiting.index(run_id), poll) else 0


def offset(queue, run_id, poll):
    """How far into each interval on the clock the run polls, its place's share of the line: runs
    at different places in it poll at different moments.  None when the queue does not list it."""
    return _position(_load(queue), run_id, poll)[0]


def _position(saved, run_id, poll):
    try:
        waiting = saved["queue"]
        place = list(map(str, waiting)).index(run_id)
    except (ValueError, KeyError, TypeError):
        return None, None
    return poll * place / len(waiting), place


class _Integer(str):
    """Keep arbitrary integer digits for offsets, distinct from quoted numbers for timing."""


def _schedule_fields(pairs):
    saved = dict(pairs)
    if len(saved) != len(pairs):
        saved.pop("took", None)  # Keep the ordinary offset even when the hint is ambiguous.
    return saved


def _schedule(queue, run_id, poll):
    saved = _load(queue, parse_int=_Integer, object_pairs_hook=_schedule_fields)
    at, place = _position(saved, run_id, poll)
    if at is None:
        return poll, None, None
    now = time.time()
    return poll - (now - at) % poll, place, _probe_parts(saved, place, now, poll)


def _valid_ids(waiting):
    return all(type(each) is str and each for each in waiting) and len(set(waiting)) == len(waiting)


def _probe_parts(saved, place, now, poll):
    """Number of steps for a moving queue, or None to keep the ordinary pace."""
    # Across a fixed line, p parts cost at most (p - 1) + ... + 1 extra reads.
    waiting = saved["queue"]
    parts = max(PROBE_PARTS, math.isqrt(2 * len(waiting)))
    if not 0 < place < parts:
        return None
    took = saved.get("took")
    if not isinstance(waiting, list) or not isinstance(took, list) or not took:
        return None
    timing = saved.get("at"), saved.get("last_in"), took[-1]
    if not all(type(value) in (float, _Integer) for value in timing):
        return None
    at, last_in, latest = map(float, timing)
    if 0 <= now - last_in < poll and last_in <= at <= now and 0 <= latest < poll and _valid_ids(waiting):
        return parts
    return None


def _strict(pairs):
    """A JSON object as a dict, refusing a repeated key, of which json would keep the last."""
    if len(result := dict(pairs)) < len(pairs):
        raise ValueError("a repeated key")
    return result


def _promoted(queue, run_id, poll):
    """Whether `queue` positively shows this run first: strict JSON whose ids are distinct
    nonempty strings, this run's first, under a number stamp fresh by the clock after the read."""
    # int() refuses NaN and Infinity, tokens json takes though JSON has none.
    saved = _load(queue, parse_int=None, parse_constant=int, object_pairs_hook=_strict)
    try:
        at, waiting = saved["at"], saved["queue"]
        return (type(at) in (int, float) and 0 <= time.time() - at < stale_after(0, poll)
                and isinstance(waiting, list) and waiting[:1] == [run_id] and _valid_ids(waiting))
    except (KeyError, TypeError, OverflowError):
        return False


def sleep_poll(queue, run_id, poll, delay, place, parts=None):
    """Sleep `delay` until the scheduled poll. With `0 < place < parts` runs ahead at that
    read, look first after `place` steps and then each step strictly
    before the deadline, returning that deadline once one finds it `_promoted`."""
    # In a moving backlog the next staggered poll may cut off every probe. Fit them
    # into the time left, at most doubling their rate even right before a poll.
    span = max(delay, poll / 2) if parts else poll
    parts = parts or PROBE_PARTS
    step, deadline = span / parts, time.monotonic() + delay
    for look in range(parts - place if place and 0 < place < parts else 0):
        wait = step if look else place * step
        if deadline - time.monotonic() <= wait:
            break
        time.sleep(wait)
        # Woken or done reading past the scheduled poll, it leaves the queue to that poll.
        if (time.monotonic() < deadline and _promoted(queue, run_id, poll)
                and time.monotonic() < deadline):
            return deadline
    if (remaining := deadline - time.monotonic()) > 0:
        time.sleep(remaining)
    return None


def head(repo, env=None):
    """The full object ID of HEAD at `repo`, or "" when it cannot be read.

    A read that fails or runs slow is no version, never a failed run: the checkout may
    be no checkout at all, or git waiting on a prompt or a network nobody here can answer.
    """
    try:
        proc = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "HEAD"],
                              capture_output=True, encoding="utf-8", errors="replace",
                              timeout=10, stdin=subprocess.DEVNULL, env=env)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


@contextlib.contextmanager
def writing(database, wait=True):
    """One writer of history.db at a time, across processes: runs, the tick and the menu each
    write, and sqlite's own wait gives up after its timeout and the write would be lost.
    Without `wait`, BlockingIOError while another writer has it."""
    with Path(database).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def connect(database):
    """A connection to history.db as every writer opens it: under `writing`, where every other
    writer on the host waits, it makes no sync SQLite could leave for later.  A write took a
    median 1.29 s on a busy disk, a dozen processes queued on the lock, the tick 96% of its time
    there, all syncing: each commit the WAL, every 1000 pages a checkpoint, each close the host's
    last, checkpointing and removing the WAL (30 Oct 2026).

    A commit runs at `synchronous=NORMAL` and never checkpoints: the tick alone does
    (`checkpoint`).  Readers take no lock of ours, and in the default journal mode a read held
    past sqlite's wait made a write give up; in WAL a reader never blocks the writer.  WAL mode
    persists in the file, so setting it is a no-op after the first write.

    Still synced under the lock: what SQLite syncs when a commit begins the WAL anew, about once
    per WAL_MAX written -- the WAL's header, and on a handle that has not synced yet its folder.
    Its ticket ff5be73dee needs it against a power cut, and only `synchronous=OFF` drops it.  A
    power cut or host crash can lose the last commits, never the database; a process dying
    loses nothing.  A process's exit can be the host's last close (`_keep`), which SQLite then
    checkpoints holding no lock of ak's: a writer in those moments waits as far as its sqlite
    timeout allows, as any write can.
    """
    connection = sqlite3.connect(database, timeout=2)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    connection.execute(f"PRAGMA journal_size_limit={WAL_MAX}")
    _keep(os.fspath(database))
    return connection


def _keep(database):
    """Keep this process's connection to the history.db it writes open for its life, having read,
    and never use it again: in WAL mode a connection that has read holds the file's shared lock
    until it closes, so no write's close is the host's last, which would checkpoint and remove the
    WAL.  One per process, as each lives under one HOME; another database's replaces it."""
    if database not in _KEPT:
        # Any thread of this process may be the one to close it, so sqlite's check stays out.
        connection = sqlite3.connect(database, timeout=2, check_same_thread=False)
        connection.execute("SELECT 1 FROM sqlite_master").fetchall()
        while _KEPT:
            _KEPT.popitem()[1].close()
        _KEPT[database] = connection


def checkpoint(database):
    """The tick's pass: move history.db's WAL into the database once it holds more than WAL_MAX.
    Passive, it neither waits on a reader or writer nor holds one through its syncs, so it takes
    no lock of ak's; one it cannot finish waits for the next tick."""
    try:
        if os.path.getsize(f"{database}-wal") > WAL_MAX:
            with contextlib.closing(connect(database)) as connection:
                connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    except (OSError, sqlite3.Error):
        pass


def add_wait(connection, run_id, wait, seconds, began, at, kind=None):
    """Add a wait's seconds to its column and end its phase row, the one begun at `began`, at
    `at`."""
    column = f"{wait}_wait_seconds"
    connection.execute(f"UPDATE runs SET {column}={column}+? WHERE run_id=?", (seconds, run_id))
    if wait == "slot":
        previous = connection.execute(
            "SELECT started_at, ended_at, wait_kind FROM phases WHERE run_id=? "
            "AND phase='slot wait' AND started_at>=? ORDER BY started_at DESC LIMIT 1",
            (run_id, began)).fetchone()
        if previous:
            # Admission clears the record's reason before the final count. Keep it; a change
            # of reason starts a new row so neither gate's last hold is erased by the other.
            kind = kind or previous[2]
            began = previous[0] if kind == previous[2] else previous[1]
    phase(connection, run_id, f"{wait} wait", began, max(began, at))
    if wait == "slot":
        connection.execute("UPDATE phases SET wait_kind=? WHERE run_id=? "
                           "AND phase='slot wait' AND started_at=?", (kind, run_id, began))


def phase(connection, run_id, name, started_at, ended_at):
    """Write the phase row, or move its end: the one under way ends at its last checkpoint."""
    connection.execute(
        "INSERT INTO phases (run_id, phase, started_at, ended_at) "
        "SELECT run_id, ?, ?, ? FROM runs WHERE run_id=? "
        "ON CONFLICT(run_id, phase, started_at) DO UPDATE SET ended_at=excluded.ended_at",
        (name, started_at, ended_at, run_id))


def count(database, run_id, began, since):
    """Add the wait since the monotonic `since` to the run's history, so a waiter that dies
    loses at most the polls since it found history free; the moment it is counted to.  One that
    finds another writer on it counts at a later poll: a hundred waiters queued on the lock
    behind a busy disk's flushes held the first in line for minutes (29 Oct 2026).  History
    never ends the wait."""
    now = time.monotonic()
    try:
        with writing(database, wait=False), contextlib.closing(connect(database)) as connection:
            add_wait(connection, run_id, "slot", max(0.0, now - since), began, time.time(), "count")
            connection.commit()
    except (OSError, sqlite3.Error):
        return since
    return now


def launch_identity(state, run_id):
    """The queued launch that survives exec, independent of notes such as a freeze."""
    if (isinstance(state, dict) and state.get("run_id") == run_id and state.get("state") == "queued"
            and state.get("slot_waiting") is True
            and ((pending := state.get("launch_pending")) is None or pending is False)
            and ((origin := state.get("resume_from")) is None or isinstance(origin, str))
            and type(state.get("pid")) is int and state["pid"] == os.getpid()
            and isinstance(birth := state.get("process_identity"), dict)
            and isinstance(birth.get("boot"), str) and birth["boot"] and type(birth.get("ticks")) is int):
        return [state["pid"], birth["boot"], birth["ticks"], origin]


@contextlib.contextmanager
def _current(owner, run_id):
    """A busy run defers the whole poll. A lost launch has nothing left to do, even on promotion."""
    if owner is None:
        yield True
        return
    path, expected = owner
    with contextlib.ExitStack() as held:
        try:
            lock = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            held.callback(os.close, lock)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        except (OSError, ValueError):
            raise SystemExit
        state = _load(path.with_name("run.json"), parse_int=None, nofollow=True, object_pairs_hook=_strict)
        if launch_identity(state, run_id) != expected:
            raise SystemExit
        yield True


def main(argv):
    queue, database, run_id, poll, repo, version, *launch = argv
    poll = float(poll)
    began, since = map(float, os.environ[SLOT_WAIT_ENV].split())
    owner = None
    if (raw := os.environ.pop(SLOT_LAUNCH_ENV, None)) is not None:
        try:
            path, expected = json.loads(raw)
            owner = Path(path), expected
        except (TypeError, ValueError, RecursionError):
            return
        if not expected:
            return
    first = True
    while True:
        # Polled from when each came back, the waiters one install move brought back together
        # all saw the next at one poll: 62 came back within five seconds, 1.7 G (29 Oct 2026).
        delay, place, parts = _schedule(queue, run_id, poll)
        # Promoted during handoff: confirm once on entry before sleeping; later polls keep their offset.
        promoted = first and place == 0 and _promoted(queue, run_id, poll)
        first = False
        wake = (promoted or sleep_poll(queue, run_id, poll, delay, place, parts) is not None
                or not behind_first(queue, run_id, time.time, poll))
        if not wake and version:
            # Git can take seconds. Never hold recovery across it or trust a read from before it.
            with _current(owner, run_id) as ready:
                if not ready:
                    continue
            wake = head(repo) not in ("", version)
        with _current(owner, run_id) as ready:
            if not ready:
                continue
            since = count(database, run_id, began, since)
            if wake:
                os.environ[SLOT_WAIT_ENV] = f"{began} {since}"
                os.execv(launch[0], launch)


if __name__ == "__main__":
    main(sys.argv[1:])
