"""Measure one sealed selection independently of the landing check it predicts."""

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

from . import (batch_replay, config, gate, gitcall, history, landing_history, record, verification_patterns,
               verification_result, verification_service, verification_worker, waiter)

# What a selected answer holds beside its pins. One missing is no answer; more are ignored,
# except `place`: "helper" where a helper measured it, absent where this machine did.
_ANSWER = {"outcome", "reported", "labels", "flaky", "absent", "seconds", "box_cpu_seconds", "peak_mb"}
_NO_SPARE = 42


def _decision(db, line, head, tree, sample, asked):
    row, started, seal, digest, _ = sample
    # The first trial adds its column. Read the schema and the open check in one snapshot.
    with db:
        db.execute("BEGIN")
        upper = landing_history._check_bound(db)
        columns = {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}
        empty = "AND verification_trial IS NULL" if "verification_trial" in columns else ""
        found = db.execute(
            "SELECT run_id, members, batch_size, after_check, verification_forecast "
            "FROM landing_decisions WHERE rowid=? AND decision='check' AND line=? AND tree_sha=? "
            "AND head_sha=? AND started_at=? AND verification_shadow=? COLLATE BINARY "
            f"AND finished_at IS NULL AND outcome IS NULL AND through_check IS NULL {empty}",
            (row, line, tree, head, started, seal)).fetchone()
    if not found:
        return
    run, members, size, after, raw = found
    if not (type(run) is str and run.strip() and type(members) is str
            and run in (batch_replay._batch(members, size) or ())
            and type(after) is int and 0 <= after <= upper and type(raw) is str
            and len(data := raw.encode()) <= landing_history._PAYLOAD_BYTES
            and hashlib.sha256(data).hexdigest() == digest):
        return
    forecast = json.loads(raw, object_pairs_hook=landing_history._unique, parse_constant=int)
    if type(forecast["v"]) is int and forecast["v"] == 1 and forecast["sample"]["files"] == asked:
        return row, line, run, tree, members, size, head, started, after, seal, raw


def _measurement(reply, pinned):
    if (type(reply) is not dict or not reply.keys() >= _ANSWER
            or any(reply.get(key) != value for key, value in pinned.items())):
        return
    origin = {"place": reply["place"]} if "place" in reply else {}
    if origin and not (type(origin["place"]) is str and origin["place"] == "helper"):
        return
    outcome, count = reply["outcome"], reply["reported"]
    if not (type(outcome) is str and outcome in ("pass", "fail", "unknown")
            and type(count) is int and 0 <= count <= verification_patterns.MAX_TESTS):
        return
    costs = {key: reply[key] for key in ("seconds", "box_cpu_seconds", "peak_mb")}
    for key, value in costs.items():
        if value is None and key != "seconds":
            continue
        if not record.finite_number(value) or value < 0:
            return
    groups = reply["labels"], reply["flaky"], reply["absent"]
    if not all(type(items) is list for items in groups) or sum(map(len, groups)) > 256:
        return
    for items in groups:
        if (not all(type(h) is str and verification_service._SHA256.fullmatch(h) for h in items)
                or items != sorted(set(items))):
            return
    labels, flaky, absent = groups
    if outcome != "unknown" and (flaky or absent or bool(labels) != (outcome == "fail")
                                 or count < len(set(pinned["asked"]).union(labels))):
        return
    return dict(pinned, outcome=outcome, reported=count, labels=labels, flaky=flaky, absent=absent, **costs, **origin)


def _save(db, path, identity, trial, write_limit):
    where = (landing_history._CHECK + "AND after_check=? AND verification_shadow=? COLLATE BINARY "
             "AND verification_forecast=? COLLATE BINARY")
    # As in waiter.connect, this optional write must not run a checkpoint under the writer lock.
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    with waiter.writing(path, wait=False), db:
        db.execute("BEGIN IMMEDIATE")
        decision = db.execute("SELECT started_at, finished_at, outcome, after_check, through_check "
                              "FROM landing_decisions " + where, identity).fetchone()
        if not decision:
            return
        started, finished, outcome, after, through = decision
        upper = landing_history._check_bound(db)
        if finished is None:
            if outcome is not None or through is not None or after > upper:
                return
        elif not (batch_replay._in_order(started, finished) and outcome in (None, "pass", "fail", "short", "over")
                  and type(through) is int and after <= through <= upper):
            return
        trial["late"] = finished is not None
        payload = json.dumps(trial, separators=(",", ":"), allow_nan=False)
        if len(payload) <= landing_history._PAYLOAD_BYTES:
            # SQLite rewrites the entire row, including any large maintenance report added during the probe.
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, write_limit)
            landing_history._attach(db, "verification_trial", payload, where, identity)


def _frozen(sample):
    if type(sample) is not tuple or len(sample) != 5:
        return False
    row, started, seal, digest, files = sample
    return (type(row) is int and row > 0 and verification_result._moment(started)
            and type(seal) is type(digest) is str and type(files) is tuple
            and len(files) <= verification_patterns.MAX_OUTPUT and all(type(name) is str for name in files))


def _measure(repo, base, head, line, tree, sample, probe):
    if not _frozen(sample):
        return
    _, started, seal, digest, files = sample
    names = list(files)
    request = verification_result.selected(names, [], [], [], [], None, False)
    subject = request and verification_service.integrated(repo, base, head, line, tree, seal)
    if not subject:
        return
    _, rules, command = subject
    pinned = dict(kind="selected", asked=request["asked"], rules=rules, commit=head, tree=tree,
                  command_sha256=json.loads(seal)["commands"])
    path = history.path()
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        write_limit = db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * landing_history._PAYLOAD_BYTES)
        db.set_progress_handler(True.__bool__, 50_000)
        identity = _decision(db, line, head, tree, sample, request["asked"])
        if not identity:
            return
        began = time.time()
        if not batch_replay._in_order(started, began):
            return
        reply = probe(command, names)
        ended = time.time()
        result = _measurement(reply, pinned)
        if result and batch_replay._in_order(began, ended):
            trial = dict(v=2 if "place" in result else 1, forecast=digest, started_at=began, finished_at=ended,
                         result=result)
            _save(db, path, identity, trial, write_limit)


@contextmanager
def _optional():
    try:
        yield
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        pass


@_optional()
def observe(repo, base, head, line, tree, sample, probe):
    """Offer the exact forecast's files once while its check is open. A deferred probe leaves no trial."""
    with config.seat_file_lock(config.STATE / "verification-trial.lock", wait=False) as held:
        if held:
            _measure(repo, base, head, line, tree, sample, probe)


@_optional()
def dispatch(repo, target, base, head, line, tree, sample):
    """Launch locally and return one chance to offer a helper if no spare turn was free."""
    if os.environ.get("AK_MAX_RUNS") == "0" or not _frozen(sample):
        return
    request = os.fspath(repo), target, base, head, line, tree, sample
    if not all(type(value) is str for value in request[:-1]):
        return
    child = verification_service._launch(__name__, request)
    if child is None:
        return
    once = iter((child,))

    @_optional()
    def later():
        proc = next(once, None)
        if proc is not None and proc.poll() == _NO_SPARE and verification_service._allowed():
            verification_service._launch(__name__, (*request, "helper"))

    return later


def _main():
    match verification_service._read_request():
        case [str(path), target, base, head, line, tree, [row, at, seal, digest, list(files)], *place]:
            repo = Path(path)
        case _:
            return
    if not (place in ([], ["helper"]) and repo.is_absolute()
            and verification_service._target(target) and verification_service._allowed()):
        return

    status = 0

    def probe(command, names):
        nonlocal status
        if place:
            reply = verification_worker.selected_away(repo, base, head, target, names)
            return reply if type(reply) is dict and "place" in reply else None
        with gate.spare_turn(repo, None, command) as env:
            if env is not None:
                return verification_worker.selected(repo, head, target, env, names)
            status = _NO_SPARE

    observe(repo, base, head, line, tree, (row, at, seal, digest, tuple(files)), probe)
    return status


if __name__ == "__main__":
    raise SystemExit(_main())
