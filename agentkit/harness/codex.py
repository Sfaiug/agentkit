"""A Codex seat owns only the threads its own Codex's SessionStart hook reports: its launch's
first, in that launch's receipt (`capture`), and each it starts since, in its record (`follow`).

Receipts are separate from session records so a late hook cannot undo a rename, overwrite
the menu's state, or recreate a stopped seat. No directory or timestamp search is involved.

This is also where the harness hooks the core asks for live -- `conversation`, `resumable`,
`reconcile`, `restart_word`, `launched`, `forget` -- because every one of them is that
evidence: a Codex thread is this seat's only where its own Codex reported it.
"""

import base64
import contextlib
import contextvars
import errno
import fcntl
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import re
import select
import shlex
import socket
import stat
import struct
import subprocess
import sys
import time
import tomllib
from typing import NamedTuple
import uuid

from .. import closed_stream, config, host, waiter
from ..parsed import _stamp

RECEIPT_ENV = "AGENTKIT_CODEX_RECEIPT"
CAPTURE_ENV = "AGENTKIT_CODEX_CAPTURE"
SOURCE = "codex-session-start"
# One key or number json would read two ways: a repeated key keeps its last value, and int()
# refuses NaN and Infinity, tokens json takes though JSON has none.
STRICT_JSON = {"object_pairs_hook": waiter._strict, "parse_constant": int}
# The owner, 8 Dec 2026, approved that "on the way back the main resumes its own original
# conversation" (`orch.switch_orchestrator`), and on 10 Dec 2026 chose "Build Codex resume".
# A thread a seat left in its own store opens again by id when its launch shares that store.
REOPENS = True
# Codex 0.175.0 writes developer_instructions only on a thread's first turn. Its rollout
# records tool, skill and environment updates on resume, but no new developer message.
FIRST_TURN_RULEBOOK = True
# The lifecycle hooks Codex 0.153.4 defines that name a state; adapters/codex.toml maps them,
# and the script they run writes down what arrived.
SEAT_EVENTS = ("UserPromptSubmit", "Stop", "Interrupt", "PermissionRequest")
SEAT_STATE = "hooks/seat-state.sh"
# ... and what rides the end of a turn beside them.  Codex documents a blocking Stop hook
# (learn.chatgpt.com/docs/hooks#stop), and 0.153.4's own `stop.command.output` schema is
# Claude's -- a `decision` of `block` with the `reason` beside it -- so the end-of-turn rule is
# the one script on both harnesses.
STOP_RULE = "hooks/orchestrator-stop.sh"
# Codex's default command deadline; only Interrupt has its separate three-second cap.
# Callbacks stay ordered: a late tool completion must not clear a newer question.
HOOK_TIMEOUT = 600
# Native async cards can disappear at a turn boundary. Record the questions before allowing
# the cards through, and resolve only the reply items the owner actually submits.
QUESTION_TOOL = "request_user_input_async"
# A Plan-mode turn asks with `request_user_input`, which waits in a dialog of the seat's own: its
# PreToolUse is the seat asking.  One group takes both tools, as Codex reads a matcher as a regex.
PLAN_TOOL = "request_user_input"
QUESTIONS = PLAN_TOOL + "(_async)?"
# What a Plan-mode card's output puts before the note the owner added to a pick (Codex 0.167).
NOTE = "user_note: "
FRESH = "starts a new Codex conversation"
BEGIN = "# --- agentkit browser bridge: managed by `ak browser mcp-register` ---"
END = "# --- end agentkit browser bridge ---"


class _Turn(NamedTuple):
    path: Path
    total: int | None
    counts: tuple
    completed: bool


def token_counts(run_dir, *, archived=False):
    """The history recount compares plain prefixes. Only worker replay includes archives."""
    for turn, earlier, _ in _thread_turns(run_dir, archived=archived):
        yield turn.path, turn.total, max(0, turn.total - (earlier.total if earlier else 0))


def _thread_turns(run_dir, *, archived=True, target=None, stop=False, replay=False):
    """Each counted turn and its thread's latest earlier one, in reporting order.

    With `target`, count only that events file's validated thread (and stop there when
    `stop` is set) so unrelated threads' rollouts are never queried speculatively.
    """
    from .. import history

    # Ordering needs only the header. Looking up a later turn's rollout now could
    # cache a miss before it comes home. Archives must be read to the end.
    @functools.cache
    def header(path):
        if path.is_file():
            thread = _thread_of(path)
            if thread or path.is_file():
                return thread, None, None
        if archived:
            thread, turn, ended = _archived_turn(path)
            # Without an exit only replay can use the identity, to credit a share
            # already recorded before the next cumulative reading.
            if turn or ended is not None or (replay and path != target):
                return thread, turn, (thread, ended)
        return None, None, None

    want = header(target)[0] if target is not None else None
    if target is not None and not want:
        return

    def group(path):
        return header(path)[0]

    latest, missed = {}, {}
    for path in history.event_paths(run_dir, archive_group=group if archived else None):
        thread, turn, retry = header(path)
        if not thread or (want is not None and thread != want):
            continue
        turn = turn or _thread_usage(path, archived=archived, retry=retry)
        if turn and turn.total is not None:
            yield turn, latest.get(thread), tuple(missed.pop(thread, ()))
            latest[thread] = turn
        elif path == target:
            return
        elif replay and turn is None:
            missed.setdefault(thread, []).append(path.parent)
        if stop and path == target:
            return


def _thread_id(event):
    thread = event.get("thread_id")
    return thread if isinstance(thread, str) and thread else None


def _thread_of(path):
    """The thread that events file names, or None."""
    from . import entries
    with contextlib.suppress(OSError):
        for event in entries(path, (b'"thread.started"',)):
            if event.get("type") == "thread.started":
                return _thread_id(event)


def _archived_end(out):
    """Exit time from a nonempty regular box process report; archive and folder times are not."""
    from .. import box
    with contextlib.suppress(OSError):
        report = (out / box.PROCESSES).lstat()
        if stat.S_ISREG(report.st_mode) and report.st_size:
            return report.st_mtime
    return None


def _archived_turn(path):
    """Collect both ends while counting, accepting neither until the gzip footer checks out."""
    from .. import history
    started = done = None

    def observe(event):
        nonlocal started, done
        if started is None and event.get("type") == "thread.started":
            started = event
        if event.get("type") == "turn.completed":
            done = event

    with contextlib.suppress(*closed_stream.STREAM_ERRORS):
        total = history.read_event_tokens(path, observe=observe)
        if started and (thread := _thread_id(started)):
            if done:
                return thread, _Turn(path, total, _by_type(_running(done.get("usage"))), True), None
            return thread, None, _archived_end(path.parent)
    return None, None, None


def tokens(out):
    """Codex reports the thread's running total; only its increase belongs to this turn."""
    from .. import history
    events = Path(out) / "events.jsonl"
    for turn, earlier, _ in _thread_turns(events.parent.parent.parent, target=events, stop=True):
        if turn.path == events:
            return max(0, turn.total - (earlier.total if earlier else 0))
    if events.is_file() and not _thread_of(events):
        return history.event_tokens(events)
    turn = _thread_usage(events)
    return turn and turn.total


def later_turns(out):
    """Only a turn with no usage could be included in another, up to the next usage."""
    for later, _ in _later_turns(out):
        yield later


def later_turn_counts(out, recorded):
    """(turn, spent) for later turns, excluding already-recorded shares of missing retries."""
    yield from _later_turns(out, recorded)


def _later_turns(out, recorded=None):
    last = Path(out) / "events.jsonl"
    if _completed_counts(last) is not None or (not last.is_file() and _archived_turn(last)[2] is None):
        return
    for turn, earlier, missed in _thread_turns(last.parent.parent.parent, target=last,
                                               replay=recorded is not None):
        if earlier and earlier.path == last:
            last = turn.path
            spent = max(0, turn.total - earlier.total)
            if missed:
                spent = max(0, spent - sum(recorded(missed)))
            yield last.parent, spent
            if turn.completed:
                return


def turn_usage(out):
    """This turn's own counts by type, under the model the worker launched it with
    (`launched_model`), as `Harness.turn_usage` gives them: none where neither its
    `turn.completed` nor its thread's rollout here tells its thread's counts (`_thread_usage`).

    Each count is its growth over the same thread's latest earlier turn `token_counts` reads,
    whatever model ran that one, as the turn's sum is.
    """
    return _turn_usage(out)


def replay_turn_usage(out, recorded):
    """`turn_usage`, subtracting recorded shares of retries whose counts are now unavailable."""
    return _turn_usage(out, recorded)


def _turn_usage(out, recorded=None):
    from . import launched_model
    out = Path(out)
    events = out / "events.jsonl"
    for turn, earlier, missed in _thread_turns(out.parent.parent, target=events, stop=True,
                                               replay=recorded is not None):
        if turn.path == events:
            break
    else:
        earlier, missed = None, ()
        turn = _thread_usage(events)
    if not turn:
        return None
    counts = turn.counts
    if earlier:
        counts = tuple(max(0, now - was) for now, was in zip(counts, earlier.counts))
    if missed:
        counts = tuple(max(0, now - was) for now, was in zip(counts, recorded(missed)))
    return None, False, {launched_model(out): counts}


def _thread_usage(events, *, archived=True, retry=None):
    """The thread total and its four counts at the end of this turn."""
    from .. import history
    if counts := _completed_counts(events):
        return _Turn(events, history.event_tokens(events), counts, True)
    # Cleanup can unlink the plain name between the header and tail reads.
    if not events.is_file():
        if not archived:
            return None
        if retry is None:
            thread, turn, ended = _archived_turn(events)
            if turn:
                return turn
            retry = thread, ended
    else:
        retry = None
        with contextlib.suppress(OSError):
            if thread := _thread_of(events):
                retry = thread, history.turn_end(events.parent)
    if retry and retry[1] is not None:
        with contextlib.suppress(OSError):
            if counts := _rolled(events, retry[1], retry[0]):
                return _Turn(events, sum(counts), counts, False)


def _completed_counts(events):
    """(input, cache write, cache read, output) the last `turn.completed` in that events file
    totals for its thread, or None where it has none."""
    from . import last_entry
    try:
        done = last_entry(events, lambda entry: entry.get("type") == "turn.completed",
                          skip=(ValueError, RecursionError))
    except OSError:
        return None
    if done is None:
        return None
    return _by_type(_running(done.get("usage")))


# The final request's count can reach the rollout just after the turn ends.
SETTLE = 5
_REPLAY_ROLLOUTS = contextvars.ContextVar("codex_replay_rollouts", default=None)


@contextlib.contextmanager
def token_replay():
    """Keep each thread's rollout counts (or miss) steady within one history replay."""
    held = _REPLAY_ROLLOUTS.set({})
    try:
        yield
    finally:
        _REPLAY_ROLLOUTS.reset(held)


@functools.lru_cache(maxsize=256)
def _rollout_counts(path, ino, mtime_ns, ctime_ns, size):
    """Cached `(timestamp, counts)` entries for one rollout file version."""
    from . import entries, moment, token_counts
    found = []
    for entry in entries(path, (b'"token_count"',)):
        payload = entry.get("payload")
        info = payload.get("info") if isinstance(payload, dict) else None
        at = moment(entry.get("timestamp"))
        if (entry.get("type") == "event_msg" and isinstance(info, dict)
                and payload.get("type") == "token_count"
                and (counts := token_counts(info.get("total_token_usage"), RUNNING))
                and at is not None):
            found.append((at, _by_type(counts)))
    return tuple(found)


def _rollout_series(root, thread):
    """Read each matching rollout version for `thread` once; unreadable files yield no counts."""
    from glob import escape, iglob
    found = []
    try:
        for name in iglob(f"*/*/*/rollout-*-{escape(thread)}*.jsonl", root_dir=root):
            path = root / name
            try:
                st = path.stat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if not path.stem.endswith(f"-{thread}") and not (
                    f"-{thread}_" in path.name and proven(thread, path)):
                continue
            found.extend(_rollout_counts(path, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
    except OSError:
        return ()
    return tuple(found)


def _rolled(events, ended, thread=None):
    """Latest rollout counts up to `ended`; steady per thread inside `token_replay`, fresh outside."""
    if ended is None or not (thread := thread or _thread_of(events)) or "/" in thread:
        return None
    root, seen = Path.home() / ".codex" / "sessions", _REPLAY_ROLLOUTS.get()
    if seen is None:
        series = _rollout_series(root, thread)
    else:
        key = (root, thread)
        if key not in seen:
            seen[key] = _rollout_series(root, thread)
        series = seen[key]
    last = None
    for at, counts in series:
        if at <= ended + SETTLE and (last is None or at >= last[0]):
            last = at, counts
    return last and last[1]


_rolled.cache_clear = _rollout_counts.cache_clear


def seat_conversations(remote):
    """Where the seat of that remote id keeps its conversations: under the usual ~/.codex, where
    adapters/codex.sh keeps every login's, so the place is the same whichever login the seat
    runs on, and stays after the seat's home is removed."""
    return Path.home() / ".codex" / "agentkit-seats" / remote


def seat_stores():
    """The one folder every seat's are in (`seat_conversations`)."""
    return [seat_conversations("")]


def _valid_launch(token):
    return isinstance(token, str) and re.fullmatch(r"[0-9a-f]{32}", token)


def path_for(record):
    token = record.get("codex_launch")
    if _valid_launch(token):
        return config.STATE / f"codex-launch-{token}.json"
    return None


def read(record, *, blocking=True, load=json.load):
    return _with_receipt(record, blocking=blocking, load=load) or {}


def _with_receipt(record, use=None, *, blocking=True, load=json.load):
    from . import unread
    path = path_for(record)
    if path:
        try:
            flags = 0 if blocking else getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK
            with (path.open() if blocking else open(path, opener=lambda name, mode: os.open(name, mode | flags))) as fh:
                if not blocking and not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                    return None
                fcntl.flock(fh, fcntl.LOCK_SH | (0 if blocking else fcntl.LOCK_NB))
                data = load(fh)
                if isinstance(data, dict) and data.get("launch") == record["codex_launch"]:
                    if use is None:
                        return data
                    # Keep this inode for its proof, but let skips through while the endpoint is read.
                    fcntl.flock(fh, fcntl.LOCK_UN)
                    return use(data, fh)
        except (OSError, ValueError, RecursionError) as exc:
            unread(exc)
    return None


def remote_home(remote):
    """The private home of a seat's remote identity, shared by launch, access and removal."""
    return config.STATE / ("codex-remote-" + remote)


def seat_dirs(home):
    return [(f"{folder}/", "codex-remote-*")
            for folder in {os.path.normpath(str(config.STATE)), os.path.normpath(f"{home}/.agentkit/state")}]


def pairing_home(target):
    """Bare arguments name seats; explicit paths name their already-created homes."""
    home = Path(target)
    if home.name != target:
        return home
    name = config.resolve_session(config.typed_session(target))
    remote = read(config.session_records().get(name, {})).get("remote")
    if not remote:
        raise config.Error(f"{name} has no Codex remote connection; open its Codex seat first")
    return remote_home(remote)


def conversation(record, cwd=None):
    """Verify the thread the seat claims (`claimed`) against the first line of its rollout."""
    found = claimed(record)
    return found[0] if found and proven(*found) else None


def proven(sid, transcript, cwd="", followed=False, *, meta=...):
    """The directory `sid` opened in, which is `cwd` where one is given, as the `session_meta` its
    rollout opens on says; None where that shows no thread of the owner's.
    Codex 0.167 says whose there, before the start's hook runs: `"thread_source": "user"` for
    one the owner opened, `"subagent"` for a subagent's.  A launch's first start may resume a
    thread from before that field, the owner's where its header names no subagent in `source`
    either; nothing but `"user"` proves a later start's, one the seat would follow (`own`)."""
    from . import unread
    try:
        if meta is ...:
            with Path(transcript).open(encoding="utf-8") as fh:
                meta = json.loads(fh.readline())
        header = meta["payload"] if meta.get("type") == "session_meta" else {}
        source = header.get("source")
        where = header.get("cwd")
        if (header.get("id") == sid and isinstance(where, str) and cwd in ("", where)
                and (header.get("thread_source") == "user"
                     or not followed and "thread_source" not in header
                     and not (isinstance(source, dict) and "subagent" in source))):
            return where
    except OSError as exc:
        unread(exc)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        unread(ValueError(f"{transcript} opens on no Codex session header: {exc!r}"))
    return None


def saved_transcript(record):
    from . import checking_lines
    path = record.get("transcript")
    if path is not None and not isinstance(path, str) and checking_lines():
        raise ValueError("invalid Codex transcript path")
    return path


def claimed(record, receipt=None):
    """(The thread, its rollout, the directory it was opened in) as the record names them where
    it names the rollout, else as the launch receipt names them where the receipt and the record
    agree on them, None where they do not: what `conversation` proves by the rollout's first
    line.  The receipt names only its launch's first start (`capture`), and a seat may have
    followed another since (`follow`) and been reopened in that one (`prepare`), which opened in
    any directory (""): a seat reopened in another folder opens its next thread there."""
    if receipt is None:
        receipt = read(record)
    if path := saved_transcript(record):
        return (record.get("conversation"), path, "") if receipt else None
    return _first_start(record, receipt)


def _first_start(record, receipt):
    event = receipt.get("event")
    # A second start marked a receipt doubtful before a seat followed its own (`follow`).
    if receipt.get("ambiguous") or not isinstance(event, dict):
        return None
    sid = event.get("session_id")
    transcript = event.get("transcript_path")
    cwd = receipt.get("cwd")
    if (not isinstance(sid, str) or not sid or sid.startswith("-")
            or not isinstance(transcript, str) or not Path(transcript).is_absolute()
            or not isinstance(cwd, str) or not Path(cwd).is_absolute()
            or event.get("hook_event_name") != "SessionStart"
            or event.get("source") not in ("startup", "resume")
            or event.get("cwd") != cwd
            or receipt.get("expected") not in (None, sid)):
        return None
    if record.get("id_source") == SOURCE and record.get("conversation") != sid:
        return None
    return sid, transcript, cwd


def _open_thread(record, receipt):
    """The thread that launch's Codex has open (`claimed`): the one it reopened until it is prompted,
    then the one its own first start on its receipt began (an older receipt could inherit its
    predecessor's).  0.180 reports no start before a first prompt, so after `/new` or `/resume` the
    one it left stands until then."""
    found = claimed(record, receipt)
    if not receipt.keys() & {"event", "ambiguous"}:
        return found if found and receipt.get("expected") in (None, found[0]) else None
    begun = receipt.get("event") and receipt.get("event_launch") == receipt.get("launch")
    return found if begun and not receipt.get("ambiguous") else None


def claim(record, cwd=None):
    """The thread the seat claims (`claimed`), beside the launch receipt and the rollout whose
    first line `conversation` proves it by."""
    receipt, found = path_for(record), claimed(record)
    return (found[0], [receipt, found[1]]) if found else (None, [receipt] if receipt else [])


def transcript(record, cwd, conversation):
    """The rollout file the new orchestrator reads the last exchange from.

    Codex names it through the seat's home, whose `sessions` is a link the seat's removal takes
    away; where the link leads stays (tools/codex-seat.py `seat_home`), so that is the path.
    The one the seat is in (`claimed`), whichever thread is asked about: a thread it left keeps
    its own in its `left` entry (`notify.left`)."""
    if not conversation:
        return None
    path = saved_transcript(record) or (read(record).get("event") or {}).get("transcript_path")
    return str(Path(path).resolve()) if isinstance(path, str) and path else None


def _remote_of(path):
    """The remote seat id whose private store holds `path`, or None."""
    try:
        parts = Path(path).resolve().relative_to(
            (Path.home() / ".codex" / "agentkit-seats").resolve()).parts
    except (OSError, RuntimeError, ValueError):
        return None
    return parts[0] if len(parts) > 1 else None


def _rollout_ids(entry):
    if entry.get("type") != "session_meta":
        raise KeyError("session_meta")
    meta = entry["payload"]
    source = meta.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    parent = (subagent or {}).get("thread_spawn") or {}
    return meta["id"], parent.get("parent_thread_id")


def _rollout_family(candidates, thread):
    """Rollouts in `candidates` whose `session_meta` is `thread` or a subagent spawned from it."""
    from . import token_family

    return token_family(candidates, [thread], _rollout_ids)


def seat_token_sources(record, conversation=None):
    root = Path.home() / ".codex"
    if conversation is not None:
        # A left entry names one thread: match its header and spawned subagents alone so it
        # never claims another thread's rollout in the same store or overwrites another login.
        candidates = [found for folder in ("sessions", "archived_sessions")
                      for found in (root / folder).rglob("rollout-*.jsonl")]
        saved = record.get("transcript")
        if isinstance(saved, str) and saved and "\x00" not in saved:
            if remote := _remote_of(saved):
                candidates.extend(seat_conversations(remote).rglob("rollout-*.jsonl"))
            else:
                try:
                    if Path(saved).is_file():
                        candidates.append(Path(saved))
                except (OSError, ValueError):
                    pass
        return _rollout_family(candidates, conversation)
    receipt = read(record)
    event = receipt.get("event")
    paths = []
    # A prepared resume leaves `receipt["event"]` empty until its own SessionStart arrives;
    # keep reading the saved transcript on the record while waiting.
    for path in (record.get("transcript"),
                 event.get("transcript_path") if isinstance(event, dict) else None):
        if isinstance(path, str) and path and "\x00" not in path:
            try:
                if (candidate := Path(path)).is_file() and candidate not in paths:
                    paths.append(candidate)
            except (OSError, ValueError):
                pass
    # A remote seat's private store holds its threads and their subagents, on every login.
    if receipt.get("remote"):
        paths.extend(seat_conversations(receipt["remote"]).rglob("rollout-*.jsonl"))
    elif record.get("conversation"):
        candidates = [found for folder in ("sessions", "archived_sessions")
                      for found in (root / folder).rglob("rollout-*.jsonl")]
        paths.extend(_rollout_family(candidates, record["conversation"]))
    return paths


# The running counts a step's `total_token_usage` and a `turn.completed`'s `usage` hold; their
# input counts the cached and the cache-written input too, their output the reasoning.
RUNNING = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")


def _count(value):
    """That value as a count of tokens, or None where it is no count."""
    return value if type(value) is int and value >= 0 else None


def _running(usage):
    """`RUNNING`'s counts in that usage: one it leaves out, or writes as no count, is 0."""
    usage = usage if isinstance(usage, dict) else {}
    return [_count(usage.get(key)) or 0 for key in RUNNING]


def _by_type(running):
    """`RUNNING`'s counts as (input, cache write, cache read, output), the input less what was
    cached or written to the cache."""
    fresh, cached, written, output = running
    return max(0, fresh - cached - written), written, cached, output


def _counts(usage, total, prior_output=0):
    """`RUNNING`'s counts in `usage`, filling a missing output from `total` beyond its input,
    else `prior_output`: 0 would hand all of it to the next step that writes one."""
    running = _running(usage)
    if _count(usage.get("output_tokens")) is None:
        fresh = _count(usage.get("input_tokens"))
        running[-1] = prior_output if fresh is None else max(0, total - fresh)
    return running


def seat_token_usage(entry, cursor):
    from . import moment
    payload = entry.get("payload") or {}
    if entry.get("type") == "turn_context":
        model = payload.get("model")
        cursor["model"] = model if isinstance(model, str) else None
        return None
    if entry.get("type") != "event_msg" or payload.get("type") != "token_count":
        return None
    info = payload.get("info")
    info = info if isinstance(info, dict) else {}
    usage = info.get("total_token_usage")
    usage = usage if isinstance(usage, dict) else {}
    total = _count(usage.get("total_tokens"))
    if total is not None and moment(entry.get("timestamp")) is not None:
        # A cursor saved before the counts were carried read steps whose counts it lacks.
        first = "total" not in cursor
        known = "running" in cursor or first
        previous, before = cursor.get("total", 0), cursor.get("running", [0] * len(RUNNING))
        running = _counts(usage, total, before[-1])
        # Codex 0.178 writes a continued session in a new rollout whose first step already carries
        # its parent's running total: count that step's own request (`last_token_usage`) when it
        # is strictly below the total and gives counts by kind, then grow from the total.
        last = info.get("last_token_usage")
        last_total = _count(last.get("total_tokens")) if isinstance(last, dict) else None
        if (first and last_total is not None and last_total < total
                and any(_count(last.get(key)) is not None for key in RUNNING)):
            spent, grown = last_total, _counts(last, last_total)
        else:
            spent = max(0, total - previous)
            grown = [max(0, now - was) for was, now in zip(before, running)]
        cursor["total"], cursor["running"] = max(previous, total), running
        return (entry["timestamp"], f"{Path(cursor['source']).name}:{total}",
                spent, cursor.get("model"), list(_by_type(grown)) if known else None)


def seat_turn(entry):
    """The turn whose end Codex wrote down with the length it timed."""
    from . import seconds
    payload = entry.get("payload")
    if (entry.get("type") == "event_msg" and isinstance(payload, dict)
            and payload.get("type") == "task_complete"
            and (length := seconds(payload.get("duration_ms"))) is not None):
        return entry.get("timestamp"), payload.get("turn_id"), length


def prompt(entry):
    """The owner's words one rollout line holds, or None for anything else."""
    # Response items also contain rules and environment text with the user role.
    # The completed UserMessage item keeps the original prompt exactly once.
    return completed(entry, "UserMessage")


def answer(entry):
    """The model's visible words one rollout line holds, commentary or final, or None."""
    return completed(entry, "AgentMessage")


def completed(entry, kind):
    """The text of the completed item of that kind one rollout line holds, or None."""
    payload = entry.get("payload")
    if (entry.get("type") != "event_msg" or not isinstance(payload, dict)
            or payload.get("type") != "item_completed"):
        return None
    item = payload.get("item")
    if not isinstance(item, dict) or item.get("type") != kind:
        return None
    content = item.get("content")
    if not isinstance(content, list):
        return None
    # A UserMessage's parts are `text`, an AgentMessage's `Text` (Codex 0.163).
    return "\n".join(part["text"] for part in content if isinstance(part, dict)
                     and part.get("type") in ("text", "Text")
                     and isinstance(part.get("text"), str)) or None


# One of these is on every line the readers below take anything from.  No other is parsed: most of
# a long rollout.
HOLDING = (b'"UserMessage"', b'"AgentMessage"', b'"compacted"', b'"function_call"',
           b'"function_call_output"')


def said(record, cwd, conversation):
    return owner(record, cwd, conversation, files_only=True)[2]


def compacted(record, cwd, conversation):
    return owner(record, cwd, conversation)[3]


def user_messages(record, cwd, conversation):
    return owner(record, cwd, conversation)[0]


def answers(record, cwd, conversation):
    """Each card answer, beside the question and choices its call asked with: an async card's
    reply to a call that Codex 0.163 names, and whose options it lists, if it has any, and a
    Plan-mode card's (`picked`)."""
    return owner(record, cwd, conversation)[1]


def owner(record, cwd, conversation, *, files_only=False):
    """(`user_messages`, `answers`, `said`, `compacted`) of a conversation, from one pass over its
    rollouts: the only one in `harness.one_read`."""
    from . import checking_lines, once
    if not checking_lines():
        paths = read_by(record, cwd, conversation)
        if files_only:
            paths = [path for path in paths if Path(path).is_file()]
        return once((_read, conversation, *paths), lambda: _read(paths, conversation))
    # Closing the seat can remove both its sessions link and its launch receipt.
    return once((owner, conversation, saved_transcript(record), path_for(record)),
                lambda: _read(read_by(record, cwd, conversation), conversation, True))


def _read(paths, conversation, strict=False):
    from . import objects, turn
    opened, asked, holding = False, {}, (b"",) if strict else HOLDING
    def rows(path):
        nonlocal opened
        with contextlib.suppress(FileNotFoundError):
            yield from lines(objects(path, check_lines=strict, holding=holding), conversation, asked)
            opened = True
    messages, answered, exchange, stood = [], [], [], None
    for path in paths:
        for number, (entry, calls, kept, replies) in enumerate(rows(path), 1):
            if kept:
                messages.append(kept)
            if one := turn(entry, prompt, answer):
                if strict and one["who"] == "user" and not kept:
                    raise ValueError(f"{path}:{number}: invalid user message timestamp")
                exchange.append(one)
            for card in card_answers(entry, calls, kept, replies):
                if card["at"] is None and card["answer"].strip():
                    raise ValueError(f"{path}:{number}: invalid card answer timestamp")
                answered.append(card)
            if summary := _summary(entry):
                stood = *summary, len(exchange)
    if not opened:
        return [], [], None, None
    return messages, answered, exchange, (*stood[:2], exchange[stood[2]:]) if stood else None


def _summary(entry):
    """The (text, when) of the compaction one rollout line records, or None for any other."""
    from . import moment
    payload, at = entry.get("payload"), moment(entry.get("timestamp"))
    if entry.get("type") != "compacted" or not isinstance(payload, dict) or at is None:
        return None
    try:
        time.localtime(at)    # even a finite number can be too large to date
    except (OverflowError, OSError, ValueError):
        return None
    text = payload.get("message")
    # On 13 Dec 2026 the owner chose to mark the compaction when OpenAI encrypts
    # the summary in replacement_history: a seat out of usage cannot ask for another.
    if not isinstance(text, str) or not text:
        text = ("Codex keeps this summary encrypted: it cannot be read here. "
                "What was said before it is in the conversation above.")
    return text, at


def card_answers(entry, calls, kept, replies):
    for call, _, asked, answer in replies or ():
        options = asked.get("options", [])    # a Codex 0.179 free-text card has no key
        if isinstance(call, str) and isinstance(options, list):
            yield {"at": kept["at"], "question": asked.get("title"), "answer": answer,
                   "choices": [{"label": option, "description": ""} for option in options]}
    yield from picked(entry, calls)


def picked(entry, calls):
    """Each answer a Plan-mode card's call holds as its output, if that rollout line is one: the
    owner answers that card in the seat's own screen, and Codex 0.167 keeps no message of theirs,
    only their pick, then any note they added, under each question's id."""
    from . import checking_lines, moment
    payload, at = entry.get("payload"), moment(entry.get("timestamp"))
    try:
        asked = calls[PLAN_TOOL, payload["call_id"]]
        if (entry["type"] != "response_item" or payload["type"] != "function_call_output"
                or at is None and not checking_lines()):
            return
        given = json.loads(payload["output"])["answers"]
    except (KeyError, TypeError, ValueError):
        return
    for question in asked:
        try:    # one with no answer under its id has a blank one; of any other shape, none
            words = given[question["id"]]["answers"] if question["id"] in given else []
            if isinstance(words, list):
                choices = [{"label": option["label"], "description": option.get("description", "")}
                           for option in question.get("options") or ()]
                # A choice's label may itself begin like a note: the pick, which comes first,
                # keeps every word of it, and each note after it still loses that beginning.
                labels = {choice["label"] for choice in choices}
                answer = "\n".join(text if n == 0 and text in labels else text.removeprefix(NOTE)
                                   for n, text in enumerate(words))
                yield {"at": at, "question": question["question"], "answer": answer,
                       "choices": choices}
        except (AttributeError, KeyError, TypeError):
            continue


def read_by(record, cwd, conversation):
    """The rollouts that thread is in, oldest first: the seat's and each continuation."""
    from . import unread
    saved = transcript(record, cwd, conversation)
    found = [Path(saved)] if saved else []
    for path in (p for _, p in _continued(Path(saved), conversation) if p != found[0]) if saved else ():
        try:
            with config.open_regular(path) as fh:
                if _heads(fh, conversation):
                    found.append(path)
        except OSError as exc:
            unread(exc)
        except BAD_HEADER as exc:
            unread(ValueError(f"{path} opens on no Codex session header: {exc!r}"))
    return [str(path) for path in sorted(found, key=lambda path: path.name)]


def calls(record, cwd, conversation, after=None):
    """Keep calls written in the owner's millisecond even before the message, in rollout order."""
    def reject_constant(token):
        raise ValueError(token)

    from . import entries, moment
    made = []
    for entry in (entry for path in read_by(record, cwd, conversation)
                  for entry in entries(path, (b'"custom_tool_call"', b'"function_call"'))):
        with contextlib.suppress(KeyError, TypeError):
            if entry["type"] != "response_item" or (
                    after is not None and moment(entry["timestamp"]) < after):
                continue
            call = entry["payload"]
            if call["type"] == "custom_tool_call":
                made.append((call["name"], call["input"]))
            elif call["type"] == "function_call":
                given = call["arguments"]
                with contextlib.suppress(TypeError, ValueError, RecursionError):
                    parsed = json.loads(given, parse_constant=reject_constant)
                    # Match handover's encoding depth. One unwritable call would lose them all.
                    "".join(map(json.JSONEncoder(allow_nan=False).encode, [parsed]))
                    given = parsed
                made.append((call["name"], given))
    return made


def lines(rollout, conversation, calls=None):
    """Each rollout line, beside the card calls asked up to it, by (tool, call id); the owner
    message it holds, or None; and the (call, index, question asked, answer) of each card
    question that message answers, or None where it is no card reply."""
    from . import user_message
    calls = {} if calls is None else calls
    for entry in rollout:
        payload = entry.get("payload")
        name = str(payload.get("name", "")).split(".")[-1] if isinstance(payload, dict) else ""
        if (re.fullmatch(QUESTIONS, name) and entry.get("type") == "response_item"
                and payload.get("type") == "function_call"):
            try:
                asked = json.loads(payload["arguments"])["questions"]
                if isinstance(asked, list) and all(isinstance(q, dict) for q in asked):
                    calls[name, payload["call_id"]] = asked
            except (KeyError, TypeError, ValueError, RecursionError):
                pass
        kept = user_message(entry.get("timestamp"), prompt(entry))
        if kept and payload.get("thread_id") == conversation:
            item = payload["item"]
            if item.get("client_id") and item["content"] in _result_content(kept["text"]):
                kept["message_id"] = item["client_id"]
        if not kept or not kept["text"].startswith("<send_user_message_question_reply>"):
            yield entry, calls, kept, None
            continue
        # Codex 0.163's submitted card reply names its call and question index.
        # A skipped/expired card emits no such owner message. Bad ids answer none.
        answered = []
        try:
            body, closing, rest = kept["text"].rpartition("</send_user_message_question_reply>")
            replies = json.loads(body.split(">", 1)[1]) if closing and not rest.strip() else []
        except (IndexError, ValueError):
            replies = []
        for reply in replies if isinstance(replies, list) else ():
            try:
                tool, call, index = json.loads(reply["questionItemId"])
                if (tool == QUESTION_TOOL and type(index) is int and index >= 0
                        and index < len(calls[tool, call])
                        and isinstance(reply.get("answer"), str) and reply["answer"].strip()):
                    answered.append((call, index, calls[tool, call][index], reply["answer"]))
            except (KeyError, IndexError, TypeError, ValueError):
                continue
        kept["replies"] = [question_id(call, index) for call, index, _, _ in answered]
        yield entry, calls, kept, answered


def error(record, cwd, conversation):
    """The error Codex recorded as the end of that thread's last turn, "" where none ends it,
    or None where it has no rollout.

    A turn that failed ends in a `task_complete` event whose `error` holds the message the seat
    showed; a `task_started` after it is a newer prompt.  The last item of a turn still in
    flight says the same, and spares reading the whole turn back to its start.
    """
    return error_at(record, cwd, conversation)[0]


def _continued(path, thread, *, newer=False):
    """(mtime_ns, path) of each continuation rollout of `thread`, or only those newer than `path`."""
    from glob import escape, iglob

    pair = "[0-9][0-9]"
    date = f"{pair}{pair}/{pair}/{pair}"
    if not path.parent.match(date) or not isinstance(thread, str) or "/" in thread:
        return
    stamp = date.replace("/", "-") + f"T{pair}-{pair}-{pair}"
    pattern = f"{date}/rollout-{stamp}-{escape(thread)}_?*.jsonl"
    saved = None
    with contextlib.suppress(OSError):
        info = path.stat() if newer else None
        if info and stat.S_ISREG(info.st_mode):
            saved = info.st_mtime_ns
    # Unlike Path.glob on 3.11, iglob skips a day removed during the scan.
    root = path.parents[3]
    for name in iglob(pattern, root_dir=root):
        candidate = root / name
        with contextlib.suppress(OSError):
            info = candidate.lstat()
            if stat.S_ISREG(info.st_mode) and (saved is None or info.st_mtime_ns > saved):
                yield info.st_mtime_ns, candidate


BAD_HEADER = ValueError, RecursionError, KeyError, TypeError, AttributeError


def _heads(fh, thread):
    """Whether that open rollout begins as `thread`'s own, not a subagent's."""
    if not (line := fh.readline()).endswith(b"\n"):
        return False
    entry = json.loads(line, **STRICT_JSON)
    header = entry["payload"] if entry.get("type") == "session_meta" else None
    source = header.get("source")
    return (header.get("id") == thread and header.get("thread_source") != "subagent"
            and not (isinstance(source, dict) and "subagent" in source))


def _last_entry(saved, thread, pick, reset=lambda: None):
    """The last line `pick` takes of the rollout Codex writes that thread in now."""
    from . import last_entry
    for _, candidate in sorted(_continued(Path(saved), thread, newer=True), reverse=True):
        try:
            with config.open_regular(candidate) as fh:
                if _heads(fh, thread):
                    # Keep reading the validated file even if archived. last_entry closes its fd.
                    return last_entry(os.dup(fh.fileno()), pick)
        except (OSError, *BAD_HEADER):
            reset()
            continue
    return last_entry(saved, pick)


def error_at(record, cwd, conversation, field="message", ended=None):
    """(error, moment) from the same `task_complete` entry `error` reads, or from the first with an
    error stamped in the whole second `ended` or the next, whatever turns ended since; the moment is
    the entry's own `timestamp`, or None where there is no such error or that entry names none."""
    # Codex 0.172.0 writes `completed_at` in whole seconds and `timestamp` to the millisecond.
    # Measured 1 Dec 2026 on a real Codex 0.172.0 seat across three logins (loopback refusing
    # the first two in the same words): after moving at 1.26 s, the continue prompt stamped at
    # 1796136851.551 and the second refusal landed at 1796136851.854 with `completed_at`
    # 1796136851, so `failed_since` read 1796136851.551 < 1796136851 as false and never parked
    # the second login or moved to the third in 240 s.  Owner, 19 Nov 2026: "Obvisouly the
    # account should switch if another has usage remaining. This should happen as fast as
    # possible."; 26 Nov 2026: "All should work the same way with ak."
    from . import SAFETY_REFUSAL, load, moment
    # Newest first.  Measured 25 Dec 2026 on Codex 0.179.0: a goal's `updatedAt` came up to 7 ms
    # before the refused turn's stamp, across a second's edge too, and a line's turn ended 0.3 s on.
    # A turn refused in there is the one that stopped the goal: of 218 real refusals in Dec 2026 the
    # fastest came 3.05 s into its turn.
    errors = []

    def turn(entry):
        payload = entry.get("payload")
        event = entry.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type")
        if ended:
            at = moment(entry.get("timestamp")) or ended + 2
            if ended <= at < ended + 2 and event == "task_complete" and payload.get("error"):
                errors.append(entry)
            return at < ended
        return entry.get("type") == "response_item" or event in ("task_started", "task_complete")
    path = transcript(record, cwd, conversation)
    if not path:
        return None, None
    entry = _last_entry(path, conversation, turn, errors.clear)
    if ended:
        entry = errors[-1] if errors else None
    payload = entry.get("payload") if entry and entry.get("type") == "event_msg" else None
    failed = payload.get("error") if payload and payload.get("type") == "task_complete" else None
    failed = failed if isinstance(failed, dict) else {}
    message = failed.get(field)
    # Its kind tells it: the words are the provider's own, change, and may name a limit or a login too.
    if field == "message" and failed.get("codex_error_info") in load("codex").safety_kinds:
        message = SAFETY_REFUSAL
    text = message.strip() if isinstance(message, str) else ""
    return text, moment(entry.get("timestamp")) if text else None


def error_kind(record, cwd, conversation):
    """`error_at`'s error's kind (`codex_error_info`): "" where it typed none, None, no rollout."""
    return error_at(record, cwd, conversation, "codex_error_info")[0]


def running(record, cwd, conversation):
    """The latest answer's model and effort, or settings applied since its turn began.

    Codex 0.166 records `/model` and effort changes before another turn answers.
    """
    from . import moment
    answered = None

    def pick(entry):
        # Read back until settings or the latest answer's turn context.
        nonlocal answered
        payload = entry.get("payload")
        if (entry.get("type") == "event_msg" and isinstance(payload, dict)
                and payload.get("type") == "thread_settings_applied"
                and isinstance(payload.get("thread_settings"), dict)
                and isinstance(payload["thread_settings"].get("model"), str)):
            return True
        if answered is None and answer(entry):
            answered = entry
        return (answered is not None and entry.get("type") == "turn_context"
                and isinstance(entry.get("payload"), dict)
                and isinstance(entry["payload"].get("model"), str))
    def reset():
        nonlocal answered
        answered = None
    path = transcript(record, cwd, conversation)
    entry = path and _last_entry(path, conversation, pick, reset)
    if entry and entry["type"] == "event_msg":
        settings = entry["payload"]["thread_settings"]
        return settings["model"], settings.get("reasoning_effort"), moment(entry.get("timestamp"))
    return ((entry["payload"]["model"], entry["payload"].get("effort"),
             moment(answered.get("timestamp"))) if entry else None)


def last_request(record, cwd, conversation):
    """The moment (`timestamp`) of the last tool result (`custom_tool_call_output`,
    `function_call_output`) on that conversation's rollout, where none of the owner's words
    stand after it (`prompt`), or None."""
    # A long turn whose login was parked while it ran is "judged by when its last request was
    # sent" ("Keep building", owner, 22 Nov 2026), and unparking applies to every harness:
    # "I want you to also apply to every other harness. All should work the same way with ak."
    # (owner, 26 Nov 2026).  Codex 0.172.0's rollout names no outgoing request; each tool's
    # result is followed by the next request to the model.
    from . import moment
    path = transcript(record, cwd, conversation)

    def result(entry):
        payload = entry.get("payload")
        return (entry.get("type") == "response_item" and isinstance(payload, dict)
                and payload.get("type") in ("custom_tool_call_output", "function_call_output"))

    try:
        entry = path and _last_entry(path, conversation, lambda e: result(e) or prompt(e) is not None)
    except (OSError, RecursionError):
        return None
    return moment(entry.get("timestamp")) if entry and result(entry) else None


def forget(record):
    """Local cleanup always completes; a failed enrollment DELETE is retried later.

    A seat whose pane already exited deletes its enrollment inline, but chatgpt.com
    may be unreachable or still see the server as online (HTTP 409). Either way the
    home stays behind with its .forgotten marker and deletion receipt, and every
    forget retries all such homes, so `ak stop` never fails on a network error and
    enrollments cannot pile up silently.
    """
    homes = []
    remote = read(record).get("remote")
    if isinstance(remote, str) and re.fullmatch(r"[0-9a-f]{32}", remote):
        homes.append(remote_home(remote))
    for marker in sorted(config.STATE.glob("codex-remote-*.forgotten")):
        if (home := marker.with_suffix("")) not in homes:
            homes.append(home)
    from .. import terminal
    taken = terminal.taken()
    for home in homes:
        try:
            subprocess.run([sys.executable, str(config.REPO / "tools/codex-seat.py"),
                            "--forget", str(home)], check=True,
                           stdin=subprocess.DEVNULL if taken else None,
                           stdout=subprocess.DEVNULL if taken else None,
                           stderr=subprocess.DEVNULL if taken else None)
        except (OSError, subprocess.CalledProcessError) as exc:
            if not taken:
                print(f"orch: Codex remote cleanup for {home.name} failed ({exc}); "
                      "its enrollment stays until the next forget", file=sys.stderr)
    retire(record)


def retire(record):
    """Drop that launch's receipt alone: the remote home is the seat's, and outlives a launch."""
    path = path_for(record)
    if path:
        path.unlink(missing_ok=True)


def title_command(name):
    return f"/rename {name}"


def title_ready(record, state):
    if not conversation(record):
        return False
    # Inline /rename works during a turn, but a cleared composer alone can also be a
    # refusal. Without its receipt, wait for the prompt before spending another try.
    attempt = record.get("title_sync") or {}
    return not (state == "working" and attempt.get("tries")
                and not attempt.get("pending", True))


def title_restores(record, title):
    """Whether an acknowledged name absent from the index needs retyping.

    Codex's own naming replaces ak's /rename after the first prompt. An empty receipt
    means the seat's name is gone from its thread; restore it with the same retry cap.
    """
    return title == ""


def session_title(record):
    """Acknowledge ak's names only: Codex stores generated and /rename names alike."""
    sid = conversation(record)
    if not sid:
        return None
    receipt = read(record)
    account = record.get("account")
    home = receipt.get("home") or str(Path.home() / (
        f".codex-{account}" if account and account != config.DEFAULT_ACCOUNT else ".codex"))
    title = ""
    try:
        with (Path(home) / "session_index.jsonl").open(encoding="utf-8") as index:
            for line in index:
                if not line.endswith("\n"):
                    break  # an append in progress is not a receipt yet
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("id") == sid:
                    value = entry.get("thread_name")
                    if isinstance(value, str):
                        title = value if value.strip() else ""
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeError):
        return None
    return title if title in (record.get("session_title"),
                              (record.get("title_sync") or {}).get("name")) else ""


def _left_thread(records, cwd, thread):
    """(remote, transcript, cwd) for a Codex thread named in `records`' `left` whose file still
    stands in a live seat store's `sessions/` as the owner's thread in `cwd`, or None."""
    if not cwd or not isinstance(thread, str) or not thread or thread.startswith("-"):
        return None
    try:
        here = Path(cwd)
        where = str(here.resolve()) if here.parts and here.is_dir() else None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    for record in records if where else ():
        left = record.get("left") if isinstance(record, dict) else None
        for was in reversed(left) if isinstance(left, list) else ():
            saved = was.get("transcript") if isinstance(was, dict) else None
            if (not isinstance(was, dict) or was.get("harness") != "codex"
                    or was.get("conversation") != thread or not isinstance(saved, str)
                    or not saved or "\x00" in saved or not Path(saved).is_absolute()):
                continue
            remote = _remote_of(saved)
            if not remote or remote_home(remote).with_suffix(".forgotten").exists():
                continue
            try:
                path = Path(saved).resolve()
                sessions = (seat_conversations(remote) / "sessions").resolve()
                if path.is_relative_to(sessions) and path.is_file() and proven(thread, path, where):
                    return remote, str(path), where
            except (OSError, RuntimeError, ValueError):
                continue
    return None


def opened(cwd, thread, account=None):
    """Has Codex that thread to resume: one a seat's `left` names in a live seat store's
    `sessions/` (`_left_thread`), or one the launched seat holds now (`resume_command`)?  The
    login is not asked."""
    # A thread ak cannot prove the seat's, or whose file is gone, is not one to resume: a move
    # back then starts a new thread, handed the whole handover.  The owner, 12 Dec 2026, asked
    # whether to reopen such threads anyway: "Accept it".
    records = config.session_records()
    if _left_thread(records.values(), cwd, thread):
        return True
    record = records.get(os.environ.get(config.SESSION_ENV))
    return bool(isinstance(thread, str) and thread and isinstance(record, dict)
                and record.get("codex_launch") and record.get("conversation") == thread
                and conversation(record) == thread)


def prepare(name, cwd, owned):
    """Save a unique launch receipt before starting the TUI. Preserve previous evidence."""
    record = config.session_records().get(name, {})
    previous = read(record)
    found = claimed(record, previous) if owned and previous.get("cwd") else None
    held = found and found[0] == owned and proven(*found)
    reopened = _left_thread([record], cwd, owned) if owned and not held else None
    if owned and not (held or reopened):
        raise config.Error("Codex ownership changed before launch; reopen the seat to start fresh")
    history = list(record.get("codex_history", []))
    if not owned and (record.get("conversation") or record.get("codex_launch")):
        history.append({key: record[key] for key in
                        ("conversation", "id_source", "codex_launch") if key in record}
                       | {"receipt": previous})
    token = uuid.uuid4().hex
    path = path_for({"codex_launch": token})
    if reopened:
        remote, saved, where = reopened
        receipt = {"launch": token, "cwd": where, "expected": owned, "remote": remote}
    else:
        # A resumed thread retains its original transcript cwd even if its checkout was removed.
        # Leave `event` empty until this launch captures its own SessionStart: `prepare` leaves
        # the previous receipt intact until `orch.launch` retires it once the new pane starts
        # (`tests/test_refused_respawn_keeps_receipt.py`), and the saved transcript on the record
        # keeps ownership, history and accounting intact while waiting.
        receipt = {"launch": token, "cwd": held or str(Path(cwd).resolve()),
                   "expected": owned, "remote": previous.get("remote") or uuid.uuid4().hex}
        if held and previous.get("home"):
            receipt["home"] = previous["home"]
        saved = str(Path(found[1]).resolve()) if held else None
    with path.open("x", encoding="utf-8") as fh:
        os.chmod(path, 0o600)
        json.dump(receipt, fh)
    # Marked, never inferred from a receipt being there: one that goes missing must not turn a
    # launch that takes its results queued (`result_thread`) into one they are typed into.
    config.update_session(name, codex_launch=token, codex_history=history or None,
                          conversation=owned, id_source=SOURCE if owned else None,
                          transcript=saved, resumable=bool(owned), codex_queues=True)
    return path


def resumable(record, cwd, conversation):
    """The receipt is the whole answer: a recorded thread alone is not one to resume into."""
    return bool(conversation)


def restart_word(record):
    """A seat whose thread is not proven comes back under its name with no past."""
    return FRESH


def reconcile(record):
    """Keep the evidence, but claim resumability only with a verified launch receipt.

    Unbound legacy ids remain in the record for diagnosis, never for resumption.
    """
    thread = conversation(record)
    fields = {"resumable": bool(thread)}
    if thread:
        fields.update(conversation=thread, id_source=SOURCE)
    return fields


def launched(name, cwd, conversation):
    """A receipt of this invocation's own, for the TUI's SessionStart hook to populate."""
    return {RECEIPT_ENV: str(prepare(name, cwd, conversation))}


def skip_observer(seat, capture, receipt=None):
    """Observe standalone Ctrl+] skips on this Codex launch's pane (`codex_skip`)."""
    from . import codex_skip
    return codex_skip.observer(seat, capture, receipt)


def side(event):
    """Is that hook's event a side chat's, beside the seat's own conversation, by the rule
    adapters/codex.side.jq gives the seat's shell hooks?  Such a chat is never a thread the seat
    owns (`proven`): it starts, ends, asks or answers nothing of the seat's and is judged against
    no plan of its."""
    return (bool(os.environ.get(CAPTURE_ENV)) and isinstance(event, dict)
            and event.get("transcript_path", "") is None)


@contextlib.contextmanager
def _locked_receipt_file(path, *, blocking=True, load=json.load):
    """Lock an existing launch receipt in place; never follow a symlink or recreate a removed one."""
    flags = getattr(os, "O_NOFOLLOW", 0) | (0 if blocking else os.O_NONBLOCK)
    with open(path, "r+", encoding="utf-8",
              opener=lambda name, mode: os.open(name, mode | flags)) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        info = os.fstat(fh.fileno())
        receipt = load(fh) if info.st_nlink and stat.S_ISREG(info.st_mode) else None
        yield receipt if isinstance(receipt, dict) else None, fh


@contextlib.contextmanager
def _locked_receipt(path, *, blocking=True):
    with _locked_receipt_file(path, blocking=blocking) as (receipt, fh):
        before = receipt.copy() if receipt is not None else None
        yield receipt
        if receipt != before:
            fh.seek(0)
            json.dump(receipt, fh)
            fh.truncate()


def capture(path, event):
    """Record harness input, never an invented id: the launch's first start of a thread of the
    owner's (`proven`), in any directory: a seat reopened in another may start its next there
    first.  A start of one not the owner's, as a subagent's, is not that, so the owner's next is.
    A later start neither replaces it nor makes it doubtful: it moves the seat only through
    `follow`, which proves the hook came from the seat's own Codex."""
    if (not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart"
            or side(event)):
        return
    try:
        # In-place under a lock: unlinking on stop wins even if this hook is already running.
        # The hook never creates a file, and only its launch's receipt can be changed.
        with _locked_receipt(path) as receipt:
            if receipt is None:
                return
            # Compaction also emits SessionStart, but starts no thread.
            if not receipt.get("event") and event.get("source") in ("startup", "resume") and proven(
                    event.get("session_id"), event.get("transcript_path")):
                receipt["event"] = event
                # Older launches could inherit an event from their predecessor.
                receipt["event_launch"] = receipt.get("launch")
            # The callback runs under the TUI's actual login, including CODEX_HOME.
            receipt["home"] = str(Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve())
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, RecursionError):
        return


def _matches_launch(record, captured):
    """Whether `captured` (`CAPTURE_ENV`), when named, matches `record`'s launch receipt."""
    if not captured:
        return True
    expected = path_for(record)
    if not expected or "\x00" in captured:
        return False
    try:
        path = Path(captured)
        return (path.is_absolute() and os.path.basename(captured) == expected.name
                and path.parent.resolve(strict=True) == expected.parent.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        return False


def follow(launched, payload, pid):
    """Another thread its own Codex starts moves the seat there (`claim`): 0.167's app server, the
    native program under npm's `codex`, fires one at the first prompt after `/new` or `/resume`.
    The record names that thread's rollout, which the receipt cannot: it names its launch's first,
    and the thread the seat left goes on being read from its own (`notify.left`).

    So does the owner's prompt in a thread: 0.169 starts none it still holds, as its launch's
    after `/new` and `/resume` back to it, and the seat would stay on the thread it left for it.

    A late hook from a superseded launch still carries its old `CAPTURE_ENV` receipt path in the
    outgoing pane; when named, it must match the seat record's current launch before moving."""
    from . import claim
    path, event = ((payload.get("transcript_path"), payload.get("hook_event_name"))
                   if isinstance(payload, dict) else (None, None))
    if isinstance(path, str) and (event == "UserPromptSubmit" or event == "SessionStart"
                                  and payload.get("source") in ("startup", "resume")):
        captured = os.environ.get(CAPTURE_ENV)
        thread = payload.get("session_id")
        if isinstance(thread, str) and f"-{thread}_" in Path(path).name:
            # Back in a thread the owner edited, its start names a continuation: the record names
            # the first rollout, from which `_continued` finds the others.
            path = str(own(config.session_record(config.resolve_session(launched)) or {}, thread) or path)

        # Checked inside `claim` against the seat record read under `claims()`.
        def filed(record, thread):
            return own(record, thread) if _matches_launch(record, captured) else None
        claim(launched, "codex", thread, path, filed, pid, native,
              id_source=SOURCE, transcript=str(Path(path).resolve()))


def native(words):
    """A Codex is its native program: a script an interpreter runs under its name is npm's entry
    point, which only runs that program (0.167), so the seat's hook has one Codex above it."""
    return bool(words) and Path(words[0]).name == "codex"


def own(record, thread):
    """That thread's rollout in the seat's own store, where it opens as the owner's in any
    directory (`proven`), or None: what a hook's payload names is only where Codex says it wrote,
    and a rollout of another seat's or another login's is none of this seat's."""
    receipt = read(record)
    paths = (seat_conversations(receipt["remote"]).rglob(f"rollout-*{thread}.jsonl")
             if isinstance(receipt.get("remote"), str) else ())
    return next((path for path in paths
                 if proven(thread, path, followed=True)), None)


def _remaining(deadline, timeout=None):
    """Cap a wait without extending an absolute monotonic deadline."""
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Codex app server deadline expired")
    return left if timeout is None else min(left, timeout)


class _TooLarge(config.Error):
    """A server's message longer than ak reads at once."""


class MainTarget(NamedTuple):
    socket: str
    rollout: Path
    launch: str
    remote: str
    sessions: Path
    endpoint: tuple
    inode: tuple
    header: bytes


def _main_target(name, expected, deadline, confirm):
    def bounded(fh, first=False):
        if not first:
            seen[Path(fh.name)] = _stamp(os.fstat(fh.fileno()))
        limit = 1 << 20
        _remaining(deadline)
        raw = (fh.readline if first else fh.read)(limit + 1)
        _remaining(deadline)
        if len(raw) > limit:
            raise ValueError("oversized record")
        return raw

    def local(path):
        _remaining(deadline)
        seen[path] = None  # The home config may be absent.
        with config.open_regular(path) as fh:
            return bounded(fh)

    def current(path):
        try:
            return _stamp(os.stat(path))
        except FileNotFoundError:
            return None

    def decode(raw):
        return json.loads(raw.decode("utf-8"), **STRICT_JSON)

    seen = {}
    record = config.session_record(name, read=lambda path: decode(local(path)))
    if (not record or record.get("conversation") not in (None, expected)
            or record.get("id_source") not in (None, SOURCE)
            or config.current_model(record.get("orchestrator"), read=local)[0] != "codex"):
        return None

    def start(receipt, fh):
        found = _open_thread(record, receipt)
        if not found or found[0] != expected:
            return None
        return receipt, found, _launch_socket(receipt, fh, read=local)

    _remaining(deadline)
    launch = _with_receipt(record, start, blocking=False, load=lambda fh: decode(bounded(fh.buffer)))
    if not launch:
        return None
    receipt, found, sock = launch
    if not sock or receipt.get("socket", sock) != sock:
        return None
    thread, path, cwd = found
    remote = receipt["remote"]
    link = remote_home(remote) / "sessions"
    # Its server has open the last continuation written since the recorded rollout, whether an
    # edit, a reopening or a /resume back began it.
    path = max(_continued(Path(path), thread, newer=True), default=(0, path))[1]
    sessions, rollout = link.resolve(strict=True), Path(path).resolve(strict=True)
    if ("\x00" in thread or "\x00" in cwd or _remote_of(rollout) not in (None, remote)
            or not rollout.parent.is_relative_to(sessions)):
        return None

    def location(info):
        if not (os.path.samestat(info, os.stat(path)) and os.path.samestat(info, rollout.stat())):
            return None
        endpoint = os.stat(sock)
        if (stat.S_ISSOCK(endpoint.st_mode) and Path(path).resolve(strict=True) == rollout
                and link.resolve(strict=True) == sessions):
            return _stamp(endpoint)

    # Keep the first inode alive. A reopened file can still supply its old header
    # after replacement, so check the location on both sides of the reread.
    _remaining(deadline)
    with config.open_regular(rollout) as first:
        info = os.fstat(first.fileno())
        directory = sessions.stat()
        header = bounded(first, first=True)
        endpoint = location(info)
        if not endpoint or not header.endswith(b"\n") or not proven(thread, rollout, cwd, meta=decode(header)):
            return None
        seen[sock] = endpoint
        _remaining(deadline)
        with config.open_regular(rollout) as second:
            if (not os.path.samestat(info, os.fstat(second.fileno())) or location(info) != endpoint
                    or bounded(second, first=True) != header):
                return None

        # An archived rollout still has a link and the same header. Verify the
        # directory entries themselves, ignoring size and timestamps on append.
        def unchanged():
            _remaining(deadline)
            if location(info) != endpoint:
                return False
            _remaining(deadline)
            if os.pread(first.fileno(), len(header), 0) != header:
                return False
            _remaining(deadline)
            return (os.path.samestat(info, os.lstat(rollout)) and os.path.samestat(directory, link.stat())
                    and all(current(p) == stamp for p, stamp in seen.items()))

        if not unchanged():
            return None
        _remaining(deadline)
        target = MainTarget(sock, rollout, receipt["launch"], remote, sessions,
                            endpoint, (info.st_dev, info.st_ino), header)
        # A seat can switch during permission. Check the same evidence without
        # starting another discovery pass after permission was granted.
        if confirm is not None:
            if not confirm(target) or not unchanged():
                return None
            _remaining(deadline)
        return target


class Refused(config.Error):
    """The server's own answer that it took none of a request."""


class Client:
    """The Unix transport is WebSocket, including its HTTP upgrade and masking."""
    @staticmethod
    def main_target(name, expected, deadline=None, *, confirm=None):
        """Local evidence for the thread the current launch has open, without connecting."""
        try:
            return _main_target(name, expected, deadline, confirm)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, MemoryError, config.Error):
            return None

    def __init__(self, path, deadline=None):
        self.deadline = deadline
        self.socket = socket.socket(socket.AF_UNIX)
        self.buffer = b""
        self.serial = 0
        self.pending = {}
        try:
            timeout = self.socket.gettimeout()
            self.socket.settimeout(15 if timeout is None else min(15, timeout))
            with self._exchange():
                self.socket.connect(path)
            key = base64.b64encode(os.urandom(16)).decode()
            request = (f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
                       f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                       "Sec-WebSocket-Version: 13\r\n\r\n").encode()
            with self._exchange():
                self.socket.sendall(request)
            while b"\r\n\r\n" not in self.buffer:
                self.more()
                if len(self.buffer) > 65536:
                    raise config.Error("Invalid Codex socket handshake")
            head, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
            accept = base64.b64encode(hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            if not head.startswith(b"HTTP/1.1 101 ") or accept not in head:
                raise config.Error("Codex socket did not accept WebSocket upgrade")
            self.call("initialize", {"clientInfo": {"name": "agentkit", "version": "1"},
                                     "capabilities": {"experimentalApi": True}})
            self.send({"method": "initialized"})
        except BaseException:
            self.close()
            raise

    @contextlib.contextmanager
    def _exchange(self):
        timeout = self.socket.gettimeout()
        self.socket.settimeout(_remaining(self.deadline, timeout))
        try:
            _remaining(self.deadline)
            yield
        finally:
            self.socket.settimeout(timeout)
        _remaining(self.deadline)

    def more(self):
        with self._exchange():
            chunk = self.socket.recv(65536)
            if not chunk:
                raise config.Error("Codex app server closed its socket")
            self.buffer += chunk

    def send(self, value, opcode=1, *, write_window=None):
        _remaining(self.deadline)
        data = json.dumps(value).encode() if opcode == 1 else value
        size, mask = len(data), os.urandom(4)
        header = bytes([128 | opcode, 128 | size]) if size < 126 else (
            bytes([128 | opcode, 254]) + struct.pack("!H", size))
        frame = header + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        with (write_window or self._exchange)():
            self.socket.sendall(frame)

    def receive(self):
        """The next message.  Its bytes leave the buffer once it is whole, as a control frame's
        between messages once answered, so a timeout (`settimeout`) partway loses none of them."""
        fragments, at = bytearray(), 0

        def read(size):
            nonlocal at
            while len(self.buffer) < at + size:
                self.more()
            at += size
            return self.buffer[at - size:at]
        while True:
            _remaining(self.deadline)
            first, second = read(2)
            size = second & 127
            if size == 126:
                size = struct.unpack("!H", read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", read(8))[0]
            if size + len(fragments) > 16 * 1024 * 1024:
                raise _TooLarge("Codex app server message too large")
            if second & 128:
                raise config.Error("Invalid Codex WebSocket frame")
            data = read(size)
            opcode = first & 15
            if opcode == 8:
                raise config.Error("Codex app server closed its connection")
            if opcode == 9:
                self.send(data, 10)
            elif opcode in (0, 1):
                fragments.extend(data)
                if first & 128:
                    self.buffer = self.buffer[at:]
                    try:
                        message = json.loads(fragments, **STRICT_JSON)
                    except (ValueError, RecursionError) as exc:
                        raise config.Error("Invalid Codex app server message") from exc
                    _remaining(self.deadline)
                    if not isinstance(message, dict):
                        raise config.Error("Invalid Codex app server message")
                    return message
            if not fragments:
                self.buffer, at = self.buffer[at:], 0

    @contextlib.contextmanager
    def _budget(self):
        previous = self.deadline
        end = time.monotonic() + 15
        self.deadline = end if previous is None else min(end, previous)
        try:
            yield
        finally:
            self.deadline = previous

    def call(self, method, params=None, *, write_window=None):
        with self._budget(), contextlib.ExitStack() as stack:
            self.serial += 1
            request = self.serial   # a call inside `write_window` advances `self.serial`
            self.pending[request] = None
            stack.callback(self.pending.pop, request, None)
            self.send({"id": request, "method": method, "params": params}, write_window=write_window)
            while self.pending[request] is None:
                message = self.receive()
                if (isinstance(message.get("method"), str)
                        and "result" not in message and "error" not in message):
                    continue
                if "method" in message or type(message.get("id")) is not int:
                    raise config.Error("Invalid Codex app server reply")
                if message["id"] in self.pending and self.pending[message["id"]] is None:
                    self.pending[message["id"]] = message
            message = self.pending[request]
            error = message.get("error")
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                # Overloaded or invalid: never begun, as an internal error's (-32603) may have been.
                refused = error.get("code") in (-32001, -32600, -32602)
                raise (Refused if refused else config.Error)(error["message"])
            if "error" in message or not isinstance(message.get("result"), dict):
                raise config.Error("Invalid Codex app server reply")
            _remaining(self.deadline)
            return message["result"]

    def thread_activity(self, thread, rollout):
        """Activity of `thread` on its canonical regular `rollout`, or None when unknown."""
        try:
            with self._budget():
                _remaining(self.deadline)
                if (not isinstance(thread, str) or not thread or "\x00" in thread
                        or not isinstance(rollout, Path) or not rollout.is_absolute()
                        or rollout.resolve(strict=True) != rollout
                        or not stat.S_ISREG(rollout.lstat().st_mode)):
                    return None
                reply = self.call("thread/read", {"threadId": thread, "includeTurns": False})
                _remaining(self.deadline)
                info = reply.get("thread") if isinstance(reply, dict) else None
                status = info.get("status") if isinstance(info, dict) else None
                kind = status.get("type") if isinstance(status, dict) else None
                path = info.get("path") if isinstance(info, dict) else None
                if (not isinstance(info, dict) or info.get("id") != thread
                        or info.get("ephemeral") is not False
                        or kind not in ("idle", "active", "systemError")
                        or not isinstance(path, str) or not os.path.isabs(path)):
                    return None
                # Stat the raw string before Path() normalizes trailing `/` or `/.` away.
                raw = os.stat(path)
                resolved = Path(path).resolve(strict=True)
                target = resolved.lstat()
                if (not stat.S_ISREG(raw.st_mode) or resolved != rollout
                        or not stat.S_ISREG(target.st_mode) or not os.path.samestat(raw, target)):
                    return None
                _remaining(self.deadline)
                # `systemError` stands from a failed turn's end until the next one starts
                return "idle" if kind == "systemError" else "asking" if "waitingOn" in str(status.get("activeFlags")) else kind
        except (OSError, ValueError, RuntimeError, struct.error, config.Error):
            return None

    def close(self):
        self.socket.close()


def in_flight(client, thread):
    """The background work the seat's thread still runs, in the shape Claude Code hands its Stop
    hook, read through `client` on the seat's app server, the one place 0.163 lists it: its
    background terminals (`unified_exec`) and the sub-agents it spawned, at any depth, still
    working (`multi_agent`).  0.163 wakes the seat for neither once it ends -- a terminal's exit
    is an event and no turn (core/src/unified_exec/async_watcher.rs), a sub-agent's result waits
    for the seat's next turn (core/src/agent/control.rs, `trigger_turn` false) -- so each is a
    `terminal` or an `agent`, held and never waited on (hooks/orchestrator-stop.sh).  An agent
    `asks` what `_asks` says."""
    def pages(method, params):
        found, cursor = [], None
        while True:
            page = client.call(method, {**params, "cursor": cursor})
            found += page["data"]
            cursor = page.get("nextCursor")
            if not cursor:
                return found
    terminals = pages("thread/backgroundTerminals/list", {"threadId": thread})
    agents = pages("thread/list", {"ancestorThreadId": thread,
                                   "sourceKinds": ["subAgentThreadSpawn"]})
    return ([{"id": t["processId"], "type": "terminal", "status": "running",
              "description": t["command"]} for t in terminals]
            + [{"id": a["id"], "type": "agent", "status": "running", "asks": _asks(a),
                "description": a.get("agentNickname") or a["preview"]}
               for a in agents if a["status"]["type"] == "active"])


def _asks(thread):
    """Does that thread wait for the owner: an answer or an approval?  Its server flags each
    while the request is open, and no longer when the call's end reaches a hook (0.179)."""
    return bool(thread["status"].get("activeFlags"))


def connection_socket(record, *, allow_untagged=False):
    """The Unix socket of that seat's current launch's app server (`tools/codex-seat.py`), or
    None where `connection.json` is missing, unreadable, malformed, or belongs to another launch.
    For a bare socket-only file, a launch receipt whose proven `socket` matches the current path
    resolves; a known mismatch gives no answer, even with `allow_untagged=True` (`_asked` alone).
    Tagged connections remain authoritative."""
    if not isinstance(record, dict):
        return None
    return _with_receipt(record, lambda receipt, fh: _launch_socket(receipt, fh, allow_untagged))


_SOCKET_PROOF = "user.agentkit.codex.socket"


def _valid_remote(remote):
    return isinstance(remote, str) and remote.strip() and "/" not in remote and "\x00" not in remote


def _valid_socket(sock):
    return isinstance(sock, str) and sock.strip() and "\x00" not in sock


def _socket_proof(receipt, sock, fh):
    """True for a match, False for a conflict, None without usable evidence."""
    if "socket" in receipt:
        return receipt["socket"] == sock
    try:
        proof = json.loads(os.getxattr(fh.fileno(), _SOCKET_PROOF))
    except (AttributeError, NotImplementedError, OSError, TypeError, ValueError, RecursionError):
        return None
    if (isinstance(proof, list) and len(proof) == 3 and _valid_launch(proof[0])
            and _valid_remote(proof[1]) and _valid_socket(proof[2])):
        return proof == [receipt["launch"], receipt["remote"], sock]
    return None


def _launch_socket(receipt, fh, allow_untagged=False, *, read=Path.read_bytes):
    remote, expected = receipt.get("remote"), receipt.get("launch")
    if not (_valid_remote(remote) and _valid_launch(expected)):
        return None
    data = connection_file(remote_home(remote), read=read)
    if not data:
        return None
    sock = data["socket"]
    if "launch" not in data:
        if set(data) != {"socket"}:
            return None
        proof = _socket_proof(receipt, sock, fh)
        return sock if proof or (proof is None and allow_untagged) else None
    return sock if data["launch"] == expected else None


def connection_file(home, *, read=Path.read_bytes):
    """Parsed strict `connection.json` in `home` with a usable `socket`, or None."""
    try:
        data = json.loads(read(Path(home) / "connection.json").decode("utf-8"), **STRICT_JSON)
    except (OSError, ValueError, RecursionError):
        return None
    sock = data.get("socket") if isinstance(data, dict) else None
    return data if _valid_socket(sock) else None


def _peer_is_ancestor(conn, hook=None):
    """For a plain hook require the script's original $PPID, still its direct parent.
    Each guard starts its server in a separate session, so a replacement that adopted
    the script before bash started cannot pass as its caller either."""
    if not hasattr(socket, "SO_PEERCRED"):
        return False
    try:
        peer_pid, peer_uid, _ = struct.unpack(
            "iII", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII")))
    except (OSError, AttributeError, struct.error):
        return False
    if peer_pid <= 1 or peer_uid != os.geteuid():
        return False
    pid, seen, child_start = os.getpid(), set(), None
    if hook is not None:
        pid, caller = hook
        if caller != peer_pid:
            return False
    while pid > 1 and pid not in seen:
        seen.add(pid)
        stat = host.proc_stat(pid)
        if stat is None or stat.exited or (child_start is not None and stat.start > child_start):
            return False
        if stat.ppid == peer_pid:
            peer = host.proc_stat(peer_pid)
            return (peer is not None and not peer.exited and peer.start <= stat.start
                    and (hook is None or stat.session == peer.session))
        if hook is not None:
            return False
        pid, child_start = stat.ppid, stat.start
    return False


def prove_connection(conn, sock, home, capture_path=None, *, hook=None):
    """Record `sock` on this hook's existing launch receipt when `conn`'s same-user peer is a
    live ancestor of this hook and the receipt matches its launch and `home`."""
    path = os.environ.get(CAPTURE_ENV) if capture_path is None else capture_path
    if not (isinstance(path, str) and path and "\x00" not in path
            and _valid_socket(sock) and home and _peer_is_ancestor(conn, hook)):
        return False
    try:
        receipt_path = Path(path)
        want_parent, want_home = receipt_path.parent.resolve(), Path(home).resolve()
        load = json.load if hook is None else _bounded_receipt
        with _locked_receipt_file(receipt_path, blocking=hook is None, load=load) as (receipt, fh):
            if receipt is None:
                return False
            expected = path_for({"codex_launch": receipt.get("launch")})
            remote = receipt.get("remote")
            if (not expected or receipt_path.name != expected.name
                    or expected.parent.resolve() != want_parent
                    or not _valid_remote(remote) or remote_home(remote).resolve() != want_home):
                return False
            proof = _socket_proof(receipt, sock, fh)
            if proof is not None:
                return proof
            # A short JSON rewrite could lose the launch. One attribute commits all
            # the evidence together, on this inode even if the seat retires it.
            value = json.dumps([receipt["launch"], remote, sock]).encode()
            os.setxattr(fh.fileno(), _SOCKET_PROOF, value, os.XATTR_CREATE)
            return True
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError, RecursionError):
        return False


def plain_stop(script, caller):
    """Before the wrapper, the server ran the shell hook directly. A connect alone
    identifies its peer, without asking a server waiting on its hook to reply."""
    home = os.environ.get("CODEX_HOME")
    if not home or not os.environ.get(CAPTURE_ENV):
        return
    age = host.process_age(script)
    if age is None or age >= HOOK_TIMEOUT - 1:
        return

    def read(path):
        with config.open_regular(path) as fh:
            os.set_blocking(fh.fileno(), False)
            return _bounded_read(fh)

    try:
        data = connection_file(home, read=read)
        if data and set(data) == {"socket"}:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.setblocking(False)
                conn.connect(data["socket"])
                prove_connection(conn, data["socket"], home, hook=(script, caller))
    except (OSError, ValueError):
        pass


def _with_main(name, expected, deadline, on_idle=None, on_known=None):
    """Use the main thread's own server while the seat still owns that rollout."""
    def observe():
        return Client.main_target(name, expected, deadline=deadline)

    try:
        target = observe()
        if target is None:
            return None
        # Keep the inode in use even if Codex removes the rollout during the call.
        with config.open_regular(target.rollout) as rollout:
            info = os.fstat(rollout.fileno())
            if (info.st_dev, info.st_ino) != target.inode:
                return None
            _remaining(deadline)
            with contextlib.closing(Client(target.socket, deadline=deadline)) as client:
                if observe() != target:
                    return None
                status = client.thread_activity(expected, target.rollout)
                if on_idle and status == "idle":
                    return on_idle(client, target)
                if on_known:
                    if not status or observe() != target:
                        return None
                    result = on_known(client, target)
                else:
                    result = status
            if observe() != target:
                return None
        _remaining(deadline)
        return result
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, struct.error, MemoryError, config.Error):
        return None


def read_thread_status(name, expected, deadline=None):
    return _with_main(name, expected, deadline)


def _bounded_read(fh):
    limit = 1 << 20
    if os.fstat(fh.fileno()).st_size > limit:
        raise ValueError("oversized record")
    raw = fh.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized record")
    return raw


def _bounded_receipt(fh):
    return json.loads(_bounded_read(fh), **STRICT_JSON)


def result_thread(record):
    """The thread a result queues on (`Harness.queues_on`): the one its launch has open
    (`_open_thread`), None while the receipt is missing, held or doubtful, or False where only
    its keyboard takes a line: a launch from before `prepare` marked it, or one not prompted yet
    that has no thread (Codex refuses `/side` there until an older chat is picked with `/resume`)
    or no server on record, where it stands before its TUI opens: an older Codex has none.  Never
    its rollout, which a FIFO would hold up."""
    if not record.get("codex_queues"):
        return False

    def opened(receipt, fh):
        found = _open_thread(record, receipt)
        if not receipt.keys() & {"event", "ambiguous"} and not (found and _launch_socket(
                receipt, fh, read=lambda path: config.read_regular(path, 1 << 20))):
            return False
        return found[0] if found else None

    try:    # it raises inside `harness.strictly`; a route only waits
        return _with_receipt(record, opened, blocking=False, load=_bounded_receipt)
    except (OSError, ValueError, RecursionError):
        return None


def _result_content(line):
    item = {"type": "text", "text": line}
    return [item], [item | {"text_elements": []}]


def queue_submission(name, expected, line, message_id, allow, receipt, deadline=None, goal=None, beside=False):
    """Queue `line` on the idle main thread, or write what `goal`, asked first and again before
    `allow`, gives instead (method and params, False for nothing, or None for `line`).  With `beside`,
    only that, and in a running turn too."""
    outcome = "unsent"
    accepted = _result_content(line)
    params = {"threadId": expected, "clientUserMessageId": message_id, "input": accepted[0]}

    def offer(client, target):
        nonlocal outcome
        instead = goal(client, target) if goal else None
        if instead is False or beside and not instead:
            return
        # A dead server can leave its socket pathname behind.
        peer = select.poll()
        peer.register(client.socket, select.POLLRDHUP)

        def confirm(current):
            if current != target or peer.poll(0):
                return False
            _remaining(client.deadline)
            if not goal:
                return allow() is True
            # What `allow` reads can change while the server answers, and the goal while `allow` runs:
            # Codex writes a pause to the rollout before it answers it (0.179.0, 26 Dec 2026).
            written = target.rollout.stat().st_size
            return (goal(client, target) == instead and allow() is True
                    and target.rollout.stat().st_size == written)

        # Open until the answer is read: a refusal takes the receipt back too.
        retract = lambda: None
        with contextlib.ExitStack() as cleanup:
            @contextlib.contextmanager
            def write_window():
                nonlocal outcome, retract
                _remaining(client.deadline)
                if not instead:     # only a line is a prompt whose sender its receipt has to tell
                    retract = cleanup.enter_context(receipt())
                verified = Client.main_target(name, expected, deadline=client.deadline, confirm=confirm)
                if verified is None or peer.poll(0):
                    raise config.Error("Codex queue offer withdrawn")
                with client._exchange():
                    # Even the same clientUserMessageId can enqueue twice after a lost reply.
                    outcome = "uncertain"
                    yield

            method, sent = instead or ("thread/queue/add", params)
            try:
                reply = client.call(method, sent, write_window=write_window)
            except BaseException as exc:
                if isinstance(exc, Refused):
                    outcome = "unsent"
                # Neither truncating nor closing the receipt may mask the original error.
                if outcome == "unsent":
                    cleanup.callback(retract)
                with contextlib.suppress(OSError):
                    cleanup.close()
                raise
        submission = reply.get("queuedSubmission")
        if instead or (
                isinstance(submission, dict) and isinstance(submission.get("id"), str)
                and submission["id"].strip() and submission.get("clientUserMessageId") == message_id
                and submission.get("input") in accepted):
            _remaining(deadline)
            outcome = "accepted"

    # Codex 0.180.0, 28 Dec 2026: a goal set `active` in another line's turn starts none beside it and
    # goes on as that ends; left `blocked`, its screen says "Goal stalled" for as long as that runs.
    _with_main(name, expected, deadline, offer, offer if beside else None)
    return outcome


def _asked_beside(rollout):
    """Whether the last message there came in after its goal last changed, not in a turn its owner
    then paused the goal in.  Measured on Codex 0.179.0 and 0.180.0, 26 Dec 2026: each pause is a
    `thread_goal_updated`, in a turn or between two, and no turn beside a paused goal writes one."""
    from . import last_entry

    def told(entry):
        payload = entry.get("payload")
        if entry.get("type") != "event_msg" or not isinstance(payload, dict):
            return False
        item = payload.get("item")
        return (payload.get("type") == "thread_goal_updated"
                or isinstance(item, dict) and item.get("type") == "UserMessage")
    last = last_entry(rollout, told)
    return bool(last) and last["payload"]["type"] != "thread_goal_updated"


def _goal_on(client, thread, refused=None):
    """What sets that thread's goal going again (method and params): None where it has none
    unfinished, False where its owner stopped it, but None where they paused it before the message
    whose turn the rollout `refused` ends on (`_asked_beside`)."""
    # Measured on Codex 0.179.0, 22 Dec 2026: a safety refusal leaves a goal `blocked`, a queued
    # line then runs one turn and leaves it so, and setting it `active` goes on turn after turn.
    try:
        found = client.call("thread/goal/get", {"threadId": thread})["goal"]
    except config.Error as exc:
        # Codex started with `--disable goals` has none to stop and still takes lines.  Its code,
        # -32600, is an unknown thread's too (0.179.0, 26 Dec 2026): only these words tell.
        if str(exc) != "goals feature is disabled":
            raise
        return None
    status = "complete" if found is None else found["status"]
    if status in ("blocked", "usageLimited", "active"):    # its owner stopped none of these
        return "thread/goal/set", {"threadId": thread, "status": "active", "origin": "automatic"}
    return None if status == "complete" or (
        status == "paused" and refused and _asked_beside(refused)) else False


def continue_submission(name, expected, *args, refused=False, **kwargs):
    return queue_submission(name, expected, *args, goal=lambda client, target: _goal_on(
        client, expected, refused and target.rollout), **kwargs)


def start_submission(name, expected, line, message_id, allow, *args, **kwargs):
    """Begin `line`, queued there under `message_id` with nothing beside it: an idle thread leaves it from its
    owner's Escape to their next prompt (Codex 0.180.0, 27 Dec 2026).  One begun already is refused."""
    server = None

    def standing(client, _target=None):
        nonlocal server
        server = client
        page = client.call("thread/queue/list", {"threadId": expected})
        # What else waits, on a further page too, would follow the line; one edited there is its owner's.
        return (page.get("nextCursor") is None and len(page["data"]) == 1
                and (entry := page["data"][0])["clientUserMessageId"] == message_id
                and entry["input"] in _result_content(line)
                and ("thread/queue/start", {"threadId": expected, "queuedSubmissionId": entry["id"]}))

    def still():
        # Codex starts by id whatever was queued or edited since, so the queue is read again after `allow`; the
        # seat's records `allow` reads (pause, wait and question, hook) must stand as they were through that answer.
        paths = config.session_path(name), config.seat_state_path(name), config.hook_facts_path(name)
        records = lambda: [(read := config.read_regular_stat(path)) and read[1] for path in paths]
        before = records()
        return allow() is True and bool(standing(server)) and records() == before
    return queue_submission(name, expected, line, message_id, still, *args, goal=standing, **kwargs)


def goal_stopped(record):
    return _asked(record, lambda client, thread: _goal_on(client, thread) is False)


def goal_goes_on(path, thread, log):
    """Sets the goal Codex stopped when its login's usage ran out active again, before the seat's
    screen opens: left so, it stays stopped after the one turn of the line that goes on with the cut
    one (Codex 0.179.0, 26 Dec 2026).  A goal its owner paused stays paused."""
    try:
        with contextlib.closing(Client(path)) as client:
            goal = client.call("thread/goal/get", {"threadId": thread}).get("goal") or {}
            if goal.get("status") == "usageLimited":
                client.call("thread/goal/set", {"threadId": thread, "status": "active", "origin": "automatic"})
    except (OSError, ValueError, config.Error) as exc:
        print(f"Codex goal: {exc}", file=log, flush=True)


def upgrades_seen(path, log):
    """The options that keep a seat's screen on the model picked for it.  Where Codex has a successor
    for a model it asks `Try new model` or `Use existing model` before its composer, at launch and
    at resume, and no line of ak's gets in.  It leaves that out for a model whose very successor
    `notice.model_migrations` names (Codex 0.179.0), so this names every one its server lists."""
    try:
        with contextlib.closing(Client(path)) as client:
            models = client.call("model/list", {"includeHidden": True}).get("data") or []
    except (OSError, ValueError, config.Error) as exc:
        print(f"Codex models: {exc}", file=log, flush=True)
        return []
    seen = ",".join(f"{json.dumps(m['model'])}={json.dumps(m['upgrade'])}"
                    for m in models if m.get("upgrade"))
    return ["-c", f"notice.model_migrations={{{seen}}}"] if seen else []


# How long an offer, its launch and its conversation have been still before a line neither the queue
# nor any turn there has never arrived.  Measured on 23 Dec 2026: one left the queue up to 0.3 s
# before its turn was listed, the conversation's `updatedAt` then 1.6 s old at most; and a seat
# reopened there sent what the queue still held within 2 s, unprompted.
LOST_AFTER = 300


def read_result_seen(name, expected, line, message_id, deadline=None, offered_at=None):
    """True only when a turn's userMessage matches `message_id` and `line`: one of the two most
    recent, or, given the `time.time()` it was offered at and a finite deadline, one on the older
    pages the turns started since then could have pushed it to.  False once it never arrived
    (LOST_AFTER).  Else None."""
    if not all(isinstance(v, str) and v.strip() for v in (expected, line, message_id)):
        return None
    accepted = _result_content(line)
    params = {"threadId": expected, "limit": 2, "deferImages": True}
    # A hint is a time.time(): positive and finite, compared as a saved int may not fit a float.
    # startedAt is in whole seconds, so a turn started in the offer's own second may be the result.
    since = (math.floor(offered_at)
             if all(type(value) in (int, float) for value in (offered_at, deadline))
             and 0 < offered_at < math.inf and deadline < math.inf else None)

    def named(turn):
        return (turn["id"] if isinstance(turn, dict) and isinstance(turn.get("id"), str)
                and turn["id"].strip() else None)

    def old(stamp):
        return 0 < stamp < time.time() - LOST_AFTER

    def queue(client, size):
        """The message id of each line in the queue, read `size` at a time."""
        ids, more = [], {}
        for _ in range(100 // size):        # Codex refuses a 101st line (0.180.0, 1 Jan 2027)
            page = client.call("thread/queue/list", {"threadId": expected, "limit": size, **more})
            ids += [entry["clientUserMessageId"] for entry in page["data"]]
            if page.get("nextCursor") is None:
                return ids
            more = {"cursor": page["nextCursor"]}
        raise config.Error("Codex's queue goes on past its most lines")

    def read(client, target):
        listed, whole = {}, {}
        absent = pages(client, params, False, listed)
        if absent:
            return True
        # What the queue holds no turn has yet.  One of hours takes 2 to 5.5 s to read whole
        # (1 Jan 2027), which its caller needs to begin that line (`start_submission`): none is
        # unless the queue says that it does not hold it.
        last = params | {"limit": 1, "itemsView": "full"}
        try:
            if message_id in queue(client, 100):
                return None
        except _TooLarge:
            # Its images can pass what ak reads at once, and that answer then stands unread on this
            # connection.  One line a page, any that goes meanwhile moves the next onto a page read
            # already, so only two readings alike say what it holds: 1.5 s each of 17 MB (1 Jan 2027).
            with contextlib.closing(Client(target.socket, deadline=deadline)) as client:
                ids = queue(client, 1)
                return None if message_id in ids or queue(client, 1) != ids else pages(client, last)
        launch = since is not None and old(offered_at) and path_for(config.session_record(name) or {})
        still = False
        with contextlib.suppress(OSError, config.Error):
            if launch and old(launch.stat().st_mtime):
                thread = client.call("thread/read", {"threadId": expected, "includeTurns": False}).get("thread")
                still = (isinstance(thread, dict) and thread.get("id") == expected
                         and type(thread.get("updatedAt")) is int and old(thread["updatedAt"]))
        if not still:
            absent = None
        # A summary gives a turn's first message alone: one that went into a turn its owner had
        # just begun stands behind theirs (measured on 0.180.0, 27 Dec 2026).  Read after the queue,
        # this also has a turn the line left it for since the summaries.
        try:
            return pages(client, last, absent, whole)
        except _TooLarge:
            # that turn may have the line, unless every one begun since the offer was read
            return absent if all(at < since or turn in whole for turn, at in listed.items()) else None

    def pages(client, params, absent=None, seen=None):
        """True where a turn has the line, `absent` where none since the offer does, else None.
        `seen` is given when each turn read began."""
        page, cursors, seen = client.call("thread/turns/list", params), set(), {} if seen is None else seen
        while True:
            turns, cursor = page.get("data"), page.get("nextCursor")
            if not isinstance(turns, list):
                return None
            if any(named(turn) and isinstance(turn.get("items"), list)
                   and any(isinstance(entry, dict) and entry.get("type") == "userMessage"
                           and entry.get("clientId") == message_id
                           and entry.get("content") in accepted
                           for entry in turn["items"])
                   for turn in turns):
                return True
            if since is None:
                return None
            for turn in turns:
                # a turn read before means the pages stopped going back
                if (not named(turn) or turn["id"] in seen
                        or type(turn.get("startedAt")) is not int):
                    return None
                seen[turn["id"]] = turn["startedAt"]
            # a turn started before the offer puts the result, had it arrived, on a page read
            if any(turn["startedAt"] < since for turn in turns) or cursor is None:
                return absent
            if not turns or not isinstance(cursor, str) or not cursor or cursor in cursors:
                return None
            cursors.add(cursor)
            page = client.call("thread/turns/list", params | {"cursor": cursor})

    return _with_main(name, expected, deadline, on_known=read)


def _asked(record, read, own=True):
    """What `read(client, thread)` gives of that seat's thread, asked of its own app server through
    the connection its launch writes in the seat's home (tools/codex-seat.py `connected`), or
    None where that server cannot be asked.  `own` False asks past that thread, whether proven or not."""
    thread = conversation(record) if own else ""
    sock = thread is not None and connection_socket(record, allow_untagged=True)
    if not sock:
        return None
    try:
        with contextlib.closing(Client(sock)) as client:
            return read(client, thread)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, config.Error):
        return None


def holds(record):
    """The type of each piece of background work that seat's thread runs now (`in_flight`), as its
    server says (`_asked`): no work's end starts a turn whose Stop would list it afresh."""
    return _asked(record, lambda client, thread: [task["type"] for task in in_flight(client, thread)])


def framed_draft(pane, *, for_enter=True):
    """A draft between plain rules, without whitespace. A picker's key hint
    in place of the closing rule leaves no such draft."""
    from .. import watch
    chrome = watch.screen("codex")
    composer, footer = chrome["composer"], chrome["footer"]
    if for_enter and not composer:
        return None

    def marked(row, name):
        match = composer.fullmatch(row)
        return match and match.groupdict().get(name) == row

    raws = watch._content_rows(pane)
    rows = [watch.strip_sgr(row).rstrip() for row in raws]
    at = next(iter(watch.prompt_rows(rows)), None)
    if not at or rows[at][0] not in watch.PROMPT or not re.fullmatch("─+", rows[at - 1]):
        return None
    # Only below the closing rule can a status or a key hint be chrome. Inside the
    # frame even a row that looks like another prompt is part of the owner's draft.
    end = at + 1
    while end < len(rows) and rows[end][0].isspace():
        end += 1
    if (end == len(rows) or not re.fullmatch("─+", rows[end])
            or any(watch.dim_rows(raws, chrome["faint"])[at:end])):
        return None
    # An unknown footer rules out another Enter, but cannot prove the line left.
    if for_enter:
        below = [row.lstrip() for row in rows[end + 1:]]
        if len(below) == 2 and marked(below[-1], "queue"):
            below.pop()
        elif below and footer and footer.fullmatch(below[-1]):
            below.pop()
        if below and (len(below) != 1 or not marked(below[0], "status")):
            return None
    first = watch._draft_text(rows[at], composer)
    return re.sub(r"\s+", "", first + "".join(rows[at + 1:end])) if first else None


def side_chat_open(record):
    """Whether its server has a side chat loaded: one open, shown or not, or closed within a minute (0.180.0)."""
    def source(client, thread):
        with contextlib.suppress(config.Error):     # unloaded since it was listed, or not said: no side chat
            return client.call("thread/read", {"threadId": thread, "includeTurns": False})["thread"].get("threadSource")
    return _asked(record, lambda client, _: "tui_side_chat" in (
        source(client, thread) for thread in client.call("thread/loaded/list", {})["data"]), own=False)


def goal(record):
    """What Codex keeps that seat at turn after turn (`/goal`), as its server says (`_asked`): no
    message shows it, and a rollout is not told of one cleared (0.179.0, read 23 Dec 2026)."""
    return _asked(record, lambda client, thread: (
        found := client.call("thread/goal/get", {"threadId": thread})["goal"])
        and f"{found['status']}: {found['objective']}")


def goal_error(record, cwd, conversation):
    """`error_at`'s kind and moment for the turn whose error left that thread's goal `blocked`, which
    a line's turn since leaves so, else ("", None).  Measured on Codex 0.179.0 and 0.180.0, 25 Dec
    2026: the goal's `updatedAt`, in whole seconds, is that turn's end, or no turn's: its model's."""
    status, since = _asked(record, lambda client, _: (
        (found := client.call("thread/goal/get", {"threadId": conversation})["goal"])["status"],
        found["updatedAt"])) or ("", None)
    return (error_at(record, cwd, conversation, "codex_error_info", since)
            if status == "blocked" else ("", None))


def trust(hooks, matchers=None):
    """The `-c` that trusts exactly these command-line hooks, and nobody else's.

    Codex 0.160 runs a hook only once its hash is trusted and otherwise stops a new seat on
    "Hooks need review" for nobody.  It reads that trust from the command line as well as
    from the user's config.toml, keyed by layer, event, group and position, and hashes the
    hook's sorted JSON (`hook_hash` in codex-rs/hooks/src/engine/discovery.rs), which holds
    its group's matcher where it has one (`matchers`, by event).
    """
    state = {}
    for event, handlers in hooks.items():
        label = re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()
        for position, (command, timeout) in enumerate(handlers):
            identity = {"event_name": label, "hooks": [
                {"async": False, "command": command, "timeout": timeout,
                 "type": "command"}]}
            if (matchers or {}).get(event):
                identity["matcher"] = matchers[event]
            digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                               ensure_ascii=False).encode()).hexdigest()
            state[f"/<session-flags>/config.toml:{label}:0:{position}"] = "sha256:" + digest
    return "hooks.state={" + ",".join(f"{json.dumps(key)}={{trusted_hash={json.dumps(value)}}}"
                                      for key, value in state.items()) + "}"


def ask(event):
    """Keep each async question before letting Codex draw its native cards, and tell the model
    what a message does to them: Codex puts every card away for one. A completed plan still
    refuses unnecessary questions; recording failure asks the model to retry."""
    if not isinstance(event, dict) or not re.fullmatch(QUESTIONS, str(event.get("tool_name"))):
        return None
    if side(event) or os.environ.get("AK_RUN_ROLE") == "worker" or not config.current_session():
        return None
    from .. import lifecycle, notify, stop, watch
    if event["tool_name"] == PLAN_TOOL and lifecycle.subagent(event):
        # Codex refuses it too, but only after this hook (0.179): written down, it would never end
        return {"decision": "block", "reason": "Only the main thread can ask the owner"}
    try:
        refused = stop.question_refused(config.resolve_session(config.current_session()))
    except config.Error:
        refused = None
    if refused:
        return {"decision": "block", "reason": refused.rstrip(".")}     # Codex adds its own
    if event["tool_name"] != QUESTION_TOOL:
        return None
    questions = (event.get("tool_input") or {}).get("questions")
    call = event.get("tool_use_id")
    cards = [(question_line(item).strip(), question_id(call, index))
             for index, item in enumerate(questions if isinstance(questions, list) else [])
             if isinstance(item, dict)]
    try:
        for text, _ in cards or [("", None)]:
            notify.asks_first(text)
        origin = (watch.ask_origin("codex", config.native_turn(event))
                  if isinstance(call, str) and call.strip() else None)
        with contextlib.redirect_stdout(sys.stderr):
            failed = notify.shaped("needs", cards, ask_origin=origin)
    except config.Error as exc:
        # Codex adds its own period after the reason
        return {"decision": "block",
                "reason": f"ak did not ask the owner this: {str(exc).rstrip('.')}. Ask again"}
    if failed:
        return {"decision": "block", "reason": "ak could not record this question. Ask again"}
    return notify.QUESTION_CONTEXT


def answered(event):
    """Does that PostToolUse end a call while the seat's record holds a question -- one the
    owner's answer or approval let run, after which the turn runs on?  Only then is it news: any
    other call ends in a turn already running, or in one that ended -- a shell the owner's Esc
    left running, a sub-agent's call after the seat's Stop -- which it would bring back.

    Another call can end while the seat still asks: an approval's request names no call, and a
    Plan-mode question Codex refuses never ends (0.179).  So only a question's own end settles it
    outright; any other call's does once the seat's server says no thread asks, or cannot say.
    A sub-agent's never settles a question: it can end before the dialog opens, unflagged yet."""
    if (not isinstance(event, dict) or event.get("hook_event_name") != "PostToolUse"
            or os.environ.get("AK_RUN_ROLE") == "worker"):
        return False
    name = config.current_session()
    if not name:
        return False
    from .. import lifecycle
    asked = lifecycle.facts(name)
    if lifecycle.state("codex", asked)[0] != "asking":
        return False
    if asked.get("kind") == PLAN_TOOL:
        if event.get("tool_name") == PLAN_TOOL:
            return True
        if lifecycle.subagent(event):
            return False
    try:
        with contextlib.closing(Client(connection_file(os.environ["CODEX_HOME"])["socket"])) as client:
            thread = event["session_id"]
            main = client.call("thread/read", {"threadId": thread, "includeTurns": False})["thread"]
            return not (_asks(main) or any(task.get("asks") for task in in_flight(client, thread)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, config.Error):
        return True


def question_id(call, index):
    """The card's identity survives repeated wording and the turn's end."""
    return json.dumps([QUESTION_TOOL, call, index])


def question_line(item):
    """One question the tool was called with, as the owner reads it: its title, its options
    numbered after it, so a number answers it."""
    title = " ".join(str(item.get("title") or "").split())
    options = item.get("options")
    options = [" ".join(str(option).split()) for option in options
               if str(option).strip()] if isinstance(options, list) else []
    if not options:
        return title
    return f"{title} Options: " + " · ".join(f"{n}. {option}"
                                               for n, option in enumerate(options, 1))


def mcp_block(servers):
    """`servers` as the one marked block of ~/.codex/config.toml that `register_mcp` keeps."""
    def string(value):      # a TOML basic string: paths and flags escape as JSON's do
        return json.dumps(value)
    lines = [BEGIN]
    for name, server in servers.items():
        lines.append(f"[mcp_servers.{name}]")
        if "url" in server:
            lines.append(f"url = {string(server['url'])}")
        else:
            env = ", ".join(f"{key} = {string(value)}" for key, value in sorted(server["env"].items()))
            lines += [f"command = {string(server['command'])}",
                      "args = [" + ", ".join(string(arg) for arg in server["args"]) + "]",
                      "env = { " + env + " }"]
        lines.append("")
    return "\n".join([*lines, END]) + "\n"


ROLLOUT = re.compile(r"rollout-.+-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl")


def conversation_stores():
    """~/.codex/sessions/YYYY/MM/DD, where Codex keeps every thread's rollout and never removes
    one, and each seat's sessions and archived_sessions, kept apart (`seat_conversations`).  An
    account's home links its own to the first."""
    seats = sorted(seat_conversations("*").parent.glob("*/"))
    return [{"root": root, "pattern": "*/*/*/rollout-*.jsonl", "id": ROLLOUT}
            for root in (Path.home() / ".codex" / "sessions",
                         *(seat / name for seat in seats
                           for name in ("sessions", "archived_sessions")))]


def end_conversation(path, ends):
    """`codex delete`, which takes a thread's rollout and what Codex indexed of it at once, run
    as Codex runs on the home that indexes it, whatever home and database the caller selected:
    ~/.codex, or an open seat's own (tools/codex-seat.py `connected`), never one reached through
    a link.  Nothing indexes a closed seat's thread, so its rollout goes alone."""
    from .. import retention
    path = Path(path)
    match = ROLLOUT.fullmatch(path.name)
    if not match:
        return
    folder = path.parents[4]
    remote = folder.name if seat_conversations(folder.name) == folder else None
    home = remote and remote_home(remote)
    if not ends():
        return
    if remote is None or retention.safe(home):
        env = {key: value for key, value in os.environ.items() if key != "CODEX_SQLITE_HOME"}
        env["CODEX_HOME"] = str(home or folder)
        database = ["-c", "sqlite_home=" + json.dumps(str(home))] if home else []
        subprocess.run([config.harness_binary("codex") or "codex", *database, "delete", "--force",
                        match[1]], stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                       env=env, check=True)
    elif not os.path.lexists(home):
        path.unlink()
        drop_closed_seat(home)


def drop_closed_seat(home):
    """Every empty folder of the seat whose home (`remote_home`) is gone, bottom up, so its own
    goes once it holds no rollout: nothing indexes or reads it any more.  Asked as the home goes
    and as each of its rollouts does.  Never one reached through a link, whose folders are
    somebody else's."""
    from .. import retention
    folder = seat_conversations(home.name.removeprefix(remote_home("").name))
    if os.path.lexists(home) or not retention.safe(folder):
        return
    for directory, _, _ in os.walk(folder, topdown=False):
        with contextlib.suppress(OSError):
            os.rmdir(directory)


def config_entries():
    """~/.codex/config.toml: `register_mcp` and `trust_here` write there."""
    return {"file": Path.home() / ".codex" / "config.toml", "trust": "projects",
            "mcp": "mcp_servers"}


@contextlib.contextmanager
def _config_lock(path):
    with config.harness_lock(path):
        config.make_dir(path.parent)
        yield


def _same_toml(a, b):
    """Exact TOML value equality: distinct types never match, and unchanged NaNs do."""
    if type(a) is not type(b):
        return False
    if isinstance(a, float):
        return ((math.isnan(a) and math.isnan(b) or a == b)
                and math.copysign(1.0, a) == math.copysign(1.0, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same_toml(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_toml(x, y) for x, y in zip(a, b))
    return a == b


def install_defaults():
    """Merge install.sh's top-level defaults without losing a seat's trust entries."""
    from .. import retention
    path = config_entries()["file"]
    want = {"approval_policy": ("never", '"never"'),
            "sandbox_mode": ("danger-full-access", '"danger-full-access"'),
            "check_for_update_on_startup": (False, "false")}
    try:
        with _config_lock(path):
            try:
                raw = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                raw = ""
            except UnicodeDecodeError as exc:
                raise config.Error(f"{path} is not valid TOML, so nothing was changed: {exc}")
            try:
                before = tomllib.loads(raw)
                statements = retention.toml_statements(raw)
            except (tomllib.TOMLDecodeError, ValueError, IndexError, RecursionError) as exc:
                raise config.Error(f"{path} is not valid TOML, so nothing was changed: {exc}")
            edits, seen, at = [], set(), 0
            # Only statements before the first table header are top-level keys; lines inside
            # multiline strings or arrays belong to their pair, not here.
            for kind, key, _, end, value in statements:
                if kind == "header":
                    break
                if kind != "pair" or len(key) != 1:
                    continue
                name = key[0]
                if name in want:
                    seen.add(name)
                    target, literal = want[name]
                    if not _same_toml(before.get(name), target):
                        edits.append((value, retention.toml_value_end(raw, value), literal))
                if name in want or name == "model_reasoning_effort":
                    at = end
            missing = [f"{name} = {literal}\n"
                       for name, (_, literal) in want.items() if name not in seen]
            if missing:
                prefix = "\n" if at and not raw[:at].endswith("\n") else ""
                edits.append((at, at, prefix + "".join(missing)))
            if edits:
                parts, cursor = [], 0
                for start, stop, replacement in edits:
                    parts.append(raw[cursor:start])
                    parts.append(replacement)
                    cursor = stop
                text = "".join(parts) + raw[cursor:]
                try:
                    after = tomllib.loads(text)
                except tomllib.TOMLDecodeError as exc:
                    raise config.Error(f"{path}: merging defaults would break TOML, so nothing "
                                       f"was changed: {exc}")
                expected = {**before, **{name: target for name, (target, _) in want.items()}}
                if not _same_toml(after, expected):
                    raise config.Error(f"{path}: merging defaults would change other settings, "
                                       "so nothing was changed")
                config.replace_config(path, text)
            else:
                text = raw
    except OSError as exc:
        raise config.Error(f"cannot update {path}: {exc}") from None
    already = "already " if text == raw else ""
    return f"yolo: {path} {already}approval_policy=never, sandbox_mode=danger-full-access"


def register_mcp(servers):
    """Keep `servers` in one marked block of ~/.codex/config.toml, and nothing else.

    A block, not a rewrite: install.sh and codex itself both own keys in this file, and a
    round trip through a TOML writer would lose their comments and their ordering.  A
    `[mcp_servers.browser]` somebody wrote by hand outside the block is an error rather than a
    second one appended, because two tables of the same name do not parse at all.  A marker
    counts only as a line of its own, so a comment quoting one is no block; and the new file
    must parse to the old one with only these servers and the old block's changed, or nothing
    is written.
    """
    path = config_entries()["file"]
    try:
        with _config_lock(path):
            return _register_mcp(path, servers)
    except OSError as exc:
        raise config.Error(f"cannot write {path}: {exc}") from None


def _register_mcp(path, servers):
    raw = ""
    before = {}
    if path.exists():
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise config.Error(f"cannot read {path}: {exc}") from None
        try:
            before = tomllib.loads(raw)
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise config.Error(f"{path} is not valid TOML, so nothing was changed: {exc}")
    block, ours = mcp_block(servers), set(servers)
    lines = raw.splitlines(keepends=True)
    begins, ends = ([i for i, line in enumerate(lines) if line.strip() == marker]
                    for marker in (BEGIN, END))
    if begins or ends:
        if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
            raise config.Error(f"{path} has half of the agentkit block or more than one; repair "
                               f"or delete the lines from {BEGIN!r} to {END!r} and run this again")
        start, stop = begins[0], ends[0] + 1
        try:        # the servers the old block held are ours to replace, renamed ones too
            held = tomllib.loads("".join(lines[start:stop])).get("mcp_servers")
        except tomllib.TOMLDecodeError:
            held = None
        ours |= set(held) if isinstance(held, dict) else set()
        head, tail = "".join(lines[:start]), "".join(lines[stop:]).lstrip("\n")
        text = head + block + ("\n" + tail if tail else "")
    else:
        clash = sorted(set(before.get("mcp_servers", {})) & set(servers))
        if clash:
            raise config.Error(f"{path} already defines mcp_servers."
                               f"{', mcp_servers.'.join(clash)} outside the agentkit block; "
                               "remove those tables and run this again")
        text = (raw.rstrip("\n") + "\n\n" if raw.strip() else "") + block
    try:
        result = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:      # a bug here, caught before it lands on disk
        raise config.Error(f"the block this would write does not parse: {exc}")
    if set(result.get("mcp_servers", {})) < set(servers):
        raise config.Error(f"{path}: the block did not take effect")
    if _outside(result, ours) != _outside(before, ours):
        raise config.Error(f"{path}: registering would change settings outside the agentkit "
                           f"block, so nothing was changed; move them out from between "
                           f"{BEGIN!r} and {END!r} and run this again")
    if text == raw:
        return f"already registered in {path}"
    config.replace_config(path, text)
    return f"registered in {path}"


def _outside(data, names):
    """A parsed config less the MCP servers in `names`: what registering them leaves alone."""
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        return data
    kept = {name: entry for name, entry in servers.items() if name not in names}
    rest = {key: value for key, value in data.items() if key != "mcp_servers"}
    return {**rest, "mcp_servers": kept} if kept else rest


def _open_append(path):
    """Open `path` for read/append, returning `(fd, created)` without altering existing modes.

    Only a file created exclusively with O_CREAT|O_EXCL returns created=True, so a racing
    writer's existing permissions are never overwritten.
    """
    target = os.fspath(path)
    for _ in range(128):
        try:
            return os.open(target, os.O_RDWR | os.O_APPEND), False
        except FileNotFoundError:
            pass
        try:
            return os.open(target, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600), True
        except FileExistsError:
            try:
                link = os.readlink(target)
            except OSError:
                continue
            target = link if os.path.isabs(link) else os.path.join(os.path.dirname(target), link)
    raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))


def trust_here():
    """Mark the launch's cwd trusted in ~/.codex/config.toml, which every account's home links
    to, so the seat opens on its prompt rather than on "do you trust this folder?".

    Appended, never rewritten: the file is the user's.  Read first, so a directory trusted in
    any spelling -- its own table, a key under `[projects]`, an inline table -- gets no second
    table, which would leave a file Codex cannot parse; one that does not parse is Codex's to
    report, and stays as it is.  The appended file must parse too: a `projects` kept as an
    inline table cannot take another table, so the file stays and Codex asks for itself.  So
    does a file this cannot read or write: the trust only spares the seat Codex's question.
    """
    path, here = config_entries()["file"], str(Path.cwd().resolve())
    entry = f"\n[projects.{json.dumps(here, ensure_ascii=False)}]\ntrust_level = \"trusted\"\n"
    try:
        with _config_lock(path):
            fd, created = _open_append(path)
            try:
                fh = os.fdopen(fd, "a+", encoding="utf-8")
            except BaseException:
                os.close(fd)
                raise
            with fh:
                if created:
                    os.fchmod(fh.fileno(), 0o600)
                fh.seek(0)
                text = fh.read()
                projects = tomllib.loads(text).get("projects", {})
                if not isinstance(projects, dict) or here in projects:
                    return
                tomllib.loads(text + entry)
                fh.write(entry)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return


def first_prompt(cmd):
    """(options, prompt): a codex line split at the `--` before the seat's first message
    (adapters/codex.sh), so every option added to the line goes ahead of it."""
    at = cmd.index("--") if "--" in cmd else len(cmd)
    return cmd[:at], cmd[at:]


def predates_hooks(program):
    # Only its help tells an older Codex: on a busy host, or amid an update, none may come.
    try:
        asked = subprocess.run([program, "--help"], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return (asked.returncode == 0 and bool(asked.stdout.strip())
            and b"--dangerously-bypass-hook-trust" not in asked.stdout)


def main(argv, launch=None):
    if argv == ["hooks"]:
        # The SessionStart receipt differs on every launch, so no hooks go in the user's file.
        print("codex: hooks are installed per launch by tools/codex-seat.py (SessionStart, "
              f"{', '.join(SEAT_EVENTS)}, PreToolUse, PostToolUse); nothing to write here")
        if predates_hooks("codex"):
            print("codex: this build reports no hook support; its seats fall back to screen rules",
                  file=sys.stderr)
        return 0
    if argv == ["capture"]:
        try:
            path = os.environ.get(CAPTURE_ENV)
            if path:
                capture(path, json.load(sys.stdin))
        except ValueError:
            pass
        return 0
    if argv == ["ask"]:
        payload = sys.stdin.read()
        try:
            answer = ask(json.loads(payload))
        except ValueError:
            answer = None
        if answer:
            print(json.dumps(answer))
        if "decision" not in (answer or {}):
            # the call goes up, so the seat asks: written down only now, as a refused one asks
            # nothing; stdout is Codex's to read the decision from, and nothing else.  The
            # script, and the look it leaves running, hold what this hook was handed, as one
            # Codex runs itself does: whoever ran the hook can wait for all of it.
            try:
                subprocess.run(["bash", str(config.REPO / SEAT_STATE)], input=payload, text=True,
                               stdout=subprocess.DEVNULL, close_fds=False)
            except OSError:
                pass
        return 0
    if argv == ["answered"]:
        payload = sys.stdin.read()
        try:
            if answered(json.loads(payload)):
                subprocess.run(["bash", str(config.REPO / SEAT_STATE)], input=payload, text=True,
                               close_fds=False)
        except (OSError, ValueError, config.Error):
            pass
        return 0
    rulebook = None
    if argv[:1] == ["--rulebook"] and len(argv) > 1:
        rulebook, argv = argv[1], argv[2:]
    if not argv or argv[0] != "--" or len(argv) < 2:
        raise config.Error("usage: codex-seat.py [--rulebook <file>] -- <codex command> | capture")
    cmd, prompt = first_prompt(argv[1:])
    trust_here()
    if os.environ.get(config.ACCOUNT_ENV):
        # A named CODEX_HOME must use its own file login, never the default Keychain
        # entry, and trust must apply in this invocation's config as well.
        cmd += ["-c", 'cli_auth_credentials_store="file"', "-c",
                f'projects.{json.dumps(str(Path.cwd().resolve()))}.trust_level="trusted"']
    if rulebook:
        # The rulebook this seat is launched with.  Codex takes per-launch instructions only as
        # a config value, so the file's text goes in as one more -c here, where this launch's
        # other overrides are added -- never as a file of the user's that every Codex reads.
        # Unreadable, and codex is not started at all: a seat that came up without the rules it
        # was launched with would look like every other seat and work to nobody's rules.
        try:
            cmd += ["-c", "developer_instructions=" + Path(rulebook).read_text()]
        except OSError as exc:
            raise config.Error(f"cannot read this seat's rulebook {rulebook}: {exc}")
    # Only this invocation installs a hook. A nested adapter launch clears the callback target
    # and needs its own receipt to install another, even when it inherits the parent's env.
    receipt = os.environ.pop(RECEIPT_ENV, None)
    os.environ.pop(CAPTURE_ENV, None)
    if receipt:
        if not predates_hooks(cmd[0]):
            # CLI overrides form their own hook layer; existing configured hooks still run.
            # The help flag is a capability check only: never bypass trust for other hooks.
            hooks = {"SessionStart": [(shlex.join(
                [sys.executable, str(config.REPO / "tools/codex-seat.py"), "capture"]), HOOK_TIMEOUT)]}
            # The same launch carries the seat-state hooks: the events 0.153.x emits that say
            # what this seat is doing.  They go here rather than into ~/.codex/config.toml
            # because that file is the user's.  What each event means is
            # adapters/codex.toml's to say; that script only writes down what arrived.  A Stop
            # reaches it and the end-of-turn rule, the one that decides, with the background
            # work the seat holds added (tools/codex-seat.py `stop_hook`).
            # The script also rides SessionStart, where a compaction (0.160's `compact` source)
            # leaves the seat holding its launch's rulebook again (`orch.rulebook_compacted`).
            seat = (shlex.join(["bash", str(config.REPO / SEAT_STATE)]), HOOK_TIMEOUT)
            hooks.update((event, [seat]) for event in SEAT_EVENTS)
            hooks["Interrupt"] = [(seat[0], 3)]
            hooks["SessionStart"].append(seat)
            hooks["Stop"] = [(shlex.join(
                [sys.executable, str(config.REPO / "tools/codex-seat.py"), "stop"]), HOOK_TIMEOUT)]
            # The seat's question goes to its owner through ak (`ask`). A Plan-mode question
            # going up is written down by it, once it lets the call through, and a call's end
            # only while the seat's record holds a question (`answered`).
            hooks["PreToolUse"] = [(shlex.join(
                [sys.executable, str(config.REPO / "tools/codex-seat.py"), "ask"]), HOOK_TIMEOUT)]
            hooks["PostToolUse"] = [(shlex.join(
                [sys.executable, str(config.REPO / "tools/codex-seat.py"), "answered"]), HOOK_TIMEOUT)]
            matchers = {"PreToolUse": QUESTIONS}
            os.environ[CAPTURE_ENV] = receipt
            for event, handlers in hooks.items():
                run = ",".join(f'{{type="command",command={json.dumps(command)},timeout={timeout}}}'
                               for command, timeout in handlers)
                matcher = f"matcher={json.dumps(matchers[event])}," if event in matchers else ""
                cmd += ["-c", f'hooks.{event}=[{{{matcher}hooks=[{run}]}}]']
            cmd += ["-c", trust(hooks, matchers)]
        else:
            print("orch: Codex cannot capture seat ownership on this version; "
                  "an unbound seat starts fresh next time", file=sys.stderr)
    cmd += prompt
    if launch and receipt and os.environ.get(CAPTURE_ENV):
        return launch(cmd, receipt)
    os.execvp(cmd[0], cmd)
