"""Default branches requested for shadow verification, never evidence of coverage or freshness."""

from contextlib import ExitStack
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import stat
import time

from . import config, gitcall, local_objects, orch, record, verification_history, verification_queue, waiter

MAX_PENDING = 256
WINDOW = 1 << 16  # fits a fully JSON-escaped path or ref plus MAX_PENDING SHA-256 pairs
STATE_BYTES = 8 << 20  # ledger limit, independent of the number of published checkouts
REPORT_BYTES = 1 << 16  # one JSON report, enough for a full window of unanswered revisions
_STORAGE_ERRORS = (OSError, ValueError, RecursionError, MemoryError)


class Deferred(Exception):
    """The checkout's format is temporarily unavailable."""


def _positive(value):
    return record.finite_number(value) and value > 0


def _same(previous, target, tip):
    return previous is not None and previous.get("target") == target and previous.get("tip") == tip


def _pending(pending, tip):
    return (isinstance(pending, list) and len(pending) <= MAX_PENDING
            and all(isinstance(pair, list) and len(pair) == 2
                    and all(local_objects._oid(oid, len(tip)) for oid in pair) for pair in pending))


def _lineage(repo, previous, target, tip):
    """Keep earlier observations across gaps. Only the verifier can clear incomplete."""
    pending = previous.get("pending")
    incomplete = previous.get("incomplete") is not False
    if not _pending(pending, tip):
        pending, incomplete = [], True
    if previous.get("target") != target:
        return pending, True
    if previous.get("tip") == tip:
        return pending, incomplete

    try:
        revisions = verification_history.window(repo, previous.get("tip"), tip, MAX_PENDING)
    except gitcall.Stopped:
        revisions = None
    # A window too long to prove or an eviction from the bounded list forces a whole check.
    if revisions is None:
        return pending, True
    pending = pending + revisions
    if len(pending) > MAX_PENDING:
        return pending[-MAX_PENDING:], True
    return pending, incomplete


def _request(repo, env, previous):
    code, out, err = gitcall.tool_run(
        ["git", "-C", str(repo), "for-each-ref", "--count=1",
         "--format=%(refname)%09%(symref)%09%(objectname)%09%(objecttype)", config.RULES_REF],
        env=dict(env, GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL=""),
        timeout=1, decode=gitcall.probe_decode)
    if gitcall.stopped(code, err):
        raise gitcall.Stopped(f"git for-each-ref stopped in {repo}: {err.strip()}")
    if code != 0 or not out:
        return
    # The ref pattern also matches descendants, and a direct ref has no default branch name.
    ref, branch, tip, kind = out.removesuffix("\n").split("\t")
    if (ref != config.RULES_REF or not branch.startswith("refs/remotes/origin/")
            or kind != "commit" or not local_objects._oid(tip)):
        return
    target = branch.removeprefix("refs/remotes/")
    if not isinstance(previous, dict):
        previous = {}
    noticed = previous.get("noticed")
    if not (_positive(noticed) and _same(previous, target, tip)):
        noticed = time.time()
    if _positive(noticed):
        pending, incomplete = _lineage(repo, previous, target, tip)
        return {"target": target, "tip": tip, "noticed": noticed,
                "pending": pending, "incomplete": incomplete}


def _previous(path, wanted):
    """Bound a single entry, never the number of checkouts a previous pass could have seen."""
    def unique(pairs):
        row = dict(pairs)
        return row if len(row) == len(pairs) else None

    decoder = json.JSONDecoder(object_pairs_hook=unique)
    digest, kept = hashlib.sha256(), {}
    with config.open_regular(path) as raw, io.TextIOWrapper(raw, "utf-8", newline="") as stream:
        text, pos, eof = "", 0, False

        def take(token):
            nonlocal text, pos, eof
            if not eof and len(text) - pos < WINDOW:
                more = stream.read(WINDOW)
                eof = len(more) < WINDOW
                digest.update(more.encode())
                text, pos = text[pos:] + more, 0
            pos = json.decoder.WHITESPACE.match(text, pos).end()
            if text.startswith(token, pos):
                pos = json.decoder.WHITESPACE.match(text, pos + len(token)).end()
                return True
            return False

        if not take("{"):
            raise ValueError
        if not take("}"):
            while True:
                key, pos = decoder.raw_decode(text, pos)
                if not isinstance(key, str) or not take(":"):
                    raise ValueError
                row, pos = decoder.raw_decode(text, pos)
                if key in wanted:
                    kept[key] = row if key not in kept else None
                if take("}"):
                    break
                if not take(","):
                    raise ValueError
        if pos != len(text) or stream.read(1):
            raise ValueError
    return digest.digest(), kept


def publish(fetched):
    """Replace the last pass as a whole so gaps break continuity, even on a partial fetch."""
    path = config.STATE / "verification.json"
    try:
        digest, previous = _previous(path, set(map(str, fetched)))
    except _STORAGE_ERRORS:
        digest, previous = None, {}

    requests = {}
    for repo, env in fetched.items():
        try:
            if row := _request(repo, env, previous.get(str(repo))):
                requests[str(repo)] = row
        except record.StopRequested:
            raise
        except Exception:
            continue

    try:
        data = json.dumps(requests, sort_keys=True).encode()
        if hashlib.sha256(data).digest() != digest:
            path.parent.mkdir(parents=True, exist_ok=True)
            orch.replace_file(path, data)
        return bool(requests)
    except record.StopRequested:
        raise
    except Exception:
        return False


def _revision(target, tip):
    return (isinstance(target, str) and target.startswith("origin/") and target != "origin/"
            and local_objects._oid(tip))


def _requests(wanted):
    path = config.STATE / "verification.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return
        _, rows = _previous(path, wanted)
    except _STORAGE_ERRORS:
        return
    return {key: row if (isinstance(row, dict) and _revision(row.get("target"), row.get("tip"))
                         and _positive(row.get("noticed")) and type(row.get("incomplete")) is bool
                         and _pending(row.get("pending"), row["tip"])) else None for key, row in rows.items()}


def _history(row):
    """One bounded digest of a request's window, so an attempt never stores another window."""
    return hashlib.sha256(json.dumps([row["incomplete"], row["pending"]]).encode()).hexdigest()


def _reserved(attempt, row):
    # An attempt written before the digest proves no window, so it covers nothing.
    return _same(attempt, row["target"], row["tip"]) and attempt.get("history") == _history(row)


def _report(value):
    """Bound even a shared subtree repeated many times, and refuse lossy JSON conversions."""
    if type(value) is not dict:
        return False
    try:
        data = bytearray()
        for chunk in json.JSONEncoder(allow_nan=False).iterencode(value):
            data.extend(chunk.encode())
            if len(data) > REPORT_BYTES:
                return False
        return json.loads(data) == value
    except (TypeError, ValueError, RecursionError, MemoryError):
        return False


def _ledger(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return {"waiting": {}, "attempts": {}}
    if not stat.S_ISREG(mode):
        raise ValueError
    raw = config.read_regular(path, STATE_BYTES + 1)
    if len(raw) > STATE_BYTES:
        raise ValueError
    state = json.loads(raw.decode(), parse_constant=int, object_pairs_hook=waiter._strict)
    if not (isinstance(state, dict) and set(state) == {"waiting", "attempts"}
            and all(isinstance(v, dict) for v in state.values())):
        raise ValueError
    for key, row in state["waiting"].items():
        if not (Path(key).is_absolute() and isinstance(row, list) and len(row) == 4
                and _revision(*row[:2]) and all(map(_positive, row[2:]))):
            raise ValueError
    for key, entry in state["attempts"].items():
        if not (Path(key).is_absolute() and isinstance(entry, dict)
                and set(entry) - {"history"} == {"target", "tip", "completed", "report"}
                and _revision(entry["target"], entry["tip"]) and type(entry["completed"]) is bool
                and (_report(entry["report"]) or not entry["completed"] and entry["report"] is None)
                and ("history" not in entry or local_objects._oid(entry["history"], 64))):
            raise ValueError
    return state


def _save(path, state):
    # Compact, so a full ledger written before the digest frees room for one.
    try:
        data = json.dumps(state, allow_nan=False, separators=(",", ":")).encode()
        if len(data) <= STATE_BYTES:
            orch.replace_file(path, data)
            return True
    except _STORAGE_ERRORS:
        pass
    return False


def _offer(state, eligible, rows):
    attempts, old = state["attempts"], state["waiting"]
    requests = {k: row for k, row in rows.items() if row and not _reserved(attempts.get(k), row)}
    waiting, _ = verification_queue.offer(requests, old)
    # Notice times order arrivals within a poll. Across polls the wall clock can go backwards.
    tail = max((item[3] for item in old.values()), default=0)
    for key in sorted(waiting, key=lambda k: (waiting[k][2], k)):
        if key not in old or old[key][0] != waiting[key][0]:
            tail += 1
            waiting[key][3] = tail
    state["waiting"] = waiting | {k: old[k] for k, row in rows.items() if row is None and k in old}
    ready = {k: row for k, row in requests.items() if Path(k) in eligible}
    return verification_queue.offer(ready, waiting)[1]


def consume(registered, eligible, turn, visit):
    """Offer one current default. A reservation spends its wait even if the visit never returns.
    Return the report this call completed and saved, once its turn and the ledger are released."""
    from . import verification_service

    path = config.STATE / "verification-ledger.json"
    with ExitStack() as stack:
        try:
            if not stack.enter_context(config.seat_file_lock(path.with_suffix(".lock"), wait=False)):
                return
            previous = _ledger(path)
        except _STORAGE_ERRORS:
            return

        registered = set(map(str, registered))
        state = {name: {k: v for k, v in entries.items() if k in registered} for name, entries in previous.items()}
        rows = _requests(registered)
        ticket = _offer(state, eligible, rows) if rows is not None else None
        if state != previous and not _save(path, state):
            # Only new waits overflow: each saved wait whose target agrees stays as saved, a subset of what fit.
            saved = previous["waiting"]
            state["waiting"] = {k: saved[k] for k, wait in state["waiting"].items()
                                if k in saved and saved[k][0] == wait[0]}
            if not _save(path, state):
                return
        if ticket is None:
            return

        key, target, tip, _ = ticket
        repo, row = Path(key), rows[key]
        failure = None
        with turn(repo, deepcopy(row)) as slot:
            try:
                if slot is None or _requests({key}) != {key: row}:
                    return
                prior = state["attempts"].get(key)
                prior = prior and {k: v for k, v in prior.items() if k != "history"}
                # An interrupted read leaves the same window eligible for the next poll.
                try:
                    result = verification_service.reconcile(repo, row, prior)
                except Deferred:
                    return
                state["waiting"].pop(key, None)  # A new wait may not have fit.
                entry = dict(target=target, tip=tip, completed=False, report=prior and prior["report"],
                             history=_history(row))
                state["attempts"][key] = entry
                if result is None:  # Persist rejection before releasing the turn.
                    _save(path, state)
                    return
                if result is NotImplemented:
                    if not _save(path, state):
                        return
                    result = visit(repo, row, prior, slot)
            except BaseException as exc:
                failure = exc
                raise
        if failure is not None:  # Admission cleanup may have suppressed the failure or stop.
            raise failure
        if _report(result):
            entry.update(completed=True, report=result)
            if _save(path, state):
                return result
