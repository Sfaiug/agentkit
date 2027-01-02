"""Observe one whole split suite run or one independent selection.

`complete` sees only the rows its caller supplies. `clean_split` supplies the sealed decision's
matching landing checks. `reference` also sees retries within a piece in the same snapshot.
`split_cost` measures only a clean reference with supervised readings on one machine.
`same_tree_cost` prices only the newest check of one tree among its line's recent decisions.
`tip_reference` and `tip_repeats` read a `behind` decision's own suite. The others take a `check`.
`comparison` pairs `reference` with the decision's matching focused trial in that snapshot.
These observations neither confirm defects nor authorize release.
"""

from contextlib import closing, contextmanager, suppress
import hashlib
from itertools import groupby
import json
import math
import re
import sqlite3
import time

from . import batch_replay, history, landing_history, suite_maintenance, verification_patterns

PIECES = 1024       # a larger set is refused unread, so its caller abstains
TEXT = 1 << 16      # maximum command or alert length
# One command, so no newline: a stored list holds one command a line.
_PIECE = re.compile(r"AK_SHARD=([0-9]+/[0-9]+) ([^\n\0]+)")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_TRIAL_KEYS = frozenset(("v", "forecast", "started_at", "finished_at", "late", "result"))
_RESULT_KEYS = frozenset(("kind", "asked", "rules", "commit", "tree", "command_sha256", "outcome",
                          "reported", "labels", "flaky", "absent", "seconds", "box_cpu_seconds", "peak_mb"))


def selected(only, ran, failed, flaky, absent, code, killed):
    """What one focused command reported. Cases can add detail but cannot stand in for files."""
    from . import gate, land

    fields = only, ran, failed, flaky, absent
    if (not all(type(names) is list for names in fields)
            or not 1 <= len(only) <= verification_patterns.MAX_OUTPUT
            or len(ran) > verification_patterns.MAX_TESTS
            or len(failed) + len(flaky) + len(absent) > 256):
        return None
    hashes = []
    for names in fields:
        try:
            values = landing_history._digests(names)
        except ValueError:
            return None
        if len(values) != len(names) or any(name.splitlines() != [name] for name in names):
            return None
        hashes.append(values)
    if not all(map(suite_maintenance._file, only)):
        return None

    files, seen = set(only), set(ran)
    outcome = "unknown"
    if (killed is False and type(code) is int and gate.ran_to_end(code) and not flaky and not absent
            and files <= seen and all(land._file(name) in files for name in seen)):
        if code == 0 and not failed:
            outcome = "pass"
        elif code != 0 and failed and seen.issuperset(failed):
            outcome = "fail"
    asked, _, labels, recovered, missing = hashes
    return dict(kind="selected", outcome=outcome, reported=len(ran), asked=asked,
                labels=labels, flaky=recovered, absent=missing)


def complete(rows, digest, began, ended):
    """(repository_id, split_id, N) where the list `rows` of tuples `(repository_id, split_id,
    command, exit, rerun, narrow, requested_at, started_at, finished_at)` is exactly the N >= 2
    pieces `AK_SHARD=k/N suite`, each k once, of one repository's one split: `digest` the
    lowercase SHA-256 of the JSON `[suite]`, each piece exited 0, neither rerun nor narrowed, and
    requested, started and finished in that order within began..ended.  None for anything else."""
    if not (type(rows) is list and 2 <= len(rows) <= PIECES and type(digest) is str
            and _moment(began) and _moment(ended)):
        return None
    for row in rows:
        if not (type(row) is tuple and len(row) == 9
                and all(type(code) is int and code == 0 for code in row[3:6])):
            return None
    if _split(rows, digest, began, ended, len(rows)):
        return rows[0][0], rows[0][1], len(rows)
    return None


def _split(rows, digest, began, ended, size):
    """Group one complete split by share, keeping each share's attempts in recording order."""
    wholes, shares = set(), {}
    for row in rows:
        repository, split, command, _, _, _, requested, started, finished = row[:9]
        piece = type(command) is str and len(command) <= TEXT and _PIECE.fullmatch(command)
        if not (piece and type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
                and type(split) is str and re.fullmatch("[0-9a-f]{24}", split)
                and all(map(_moment, (requested, started, finished)))
                and began <= requested <= started <= finished <= ended):
            return None
        share, suite = piece.groups()
        wholes.add((repository, split, suite))
        shares.setdefault(share, []).append(row[3:])
    # Comparing strings admits one spelling of each share and parses no number from text.
    if len(wholes) != 1 or shares.keys() != {f"{k}/{size}" for k in range(1, size + 1)}:
        return None
    _, _, suite = wholes.pop()
    if (not suite.strip()
            or hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode()).hexdigest() != digest):
        return None
    return shares


def _moment(value):
    """Whether `value` is a positive time as SQLite gives one: an int, or a finite float."""
    return (type(value) is int or type(value) is float and math.isfinite(value)) and value > 0


def clean_split(decision_id):
    """(repository_id, split_id, N) for a sealed ordinary PASS with exactly one clean split."""
    return _read(decision_id, "split")


def reference(decision_id):
    """The sealed check's alert and whether every piece passed on its first attempt."""
    return _read(decision_id, "reference")


def tip_reference(decision_id):
    """`reference` of one sealed `behind` decision, from its `tip` pieces alone, with the alert's
    `files`, the line, its times and `members`: the runs owed a check, which proves neither that
    the tip holds them nor that a test covers them."""
    return _read(decision_id, "tip")


def tip_repeats(decision_id):
    """Both failed narrow attempts' wall seconds by share for a tip with at least two such
    shares. The rows identify attempts, not the tests they ran or why they failed."""
    return _read(decision_id, "repeats")


def split_cost(decision_id):
    """Total box CPU and the largest piece CPU, duration and reported process peak."""
    return _read(decision_id, "cost")


def same_tree_cost(line, tree):
    """split_cost of the newest check of exactly `tree` within the last batch_replay.LIMIT holds
    and checks of `line`, and its id as `decision`. An older check never stands in for it."""
    if type(line) is str and line and landing_history._oid(tree):
        return _read(None, "cost", newest=(line, tree))
    return None


def comparison(decision_id):
    """Compare one sealed check's focused trial with its whole landing result."""
    return _read(decision_id, "comparison")


def _json_object(raw):
    if type(raw) is not str or len(raw) > landing_history._PAYLOAD_BYTES:
        return None
    try:
        data = raw.encode()
        if len(data) > landing_history._PAYLOAD_BYTES:
            return None
        parsed = json.loads(raw, object_pairs_hook=landing_history._unique, parse_constant=int)
    except (ValueError, RecursionError):
        return None
    return (parsed, data) if type(parsed) is dict else None


def _trial(forecast_raw, trial_raw, head, tree, digest, began, ended):
    from . import record, verification_trial

    if not (decoded := _json_object(forecast_raw)):
        return None
    forecast, forecast_bytes = decoded
    sample = forecast.get("sample")
    asked = sample.get("files") if type(sample) is dict else None
    if (type(forecast.get("v")) is not int or forecast["v"] != 1
            or type(asked) is not list or not 1 <= len(asked) <= verification_patterns.MAX_OUTPUT
            or not all(type(h) is str and _SHA256.fullmatch(h) for h in asked)
            or asked != sorted(set(asked))):
        return None
    if not (decoded_trial := _json_object(trial_raw)):
        return None
    trial, _ = decoded_trial
    if (trial.keys() != _TRIAL_KEYS or type(trial["v"]) is not int or trial["v"] not in (1, 2)
            or type(trial["forecast"]) is not str
            or trial["forecast"] != hashlib.sha256(forecast_bytes).hexdigest()
            or type(trial["late"]) is not bool):
        return None
    started, finished, reply = trial["started_at"], trial["finished_at"], trial["result"]
    # Version 2 is version 1 plus the result's `place`, so neither can pass for the other.
    keys = _RESULT_KEYS | {"place"} if trial["v"] == 2 else _RESULT_KEYS
    if not (all(_moment(t) and record.finite_number(t) for t in (started, finished))
            and began <= started <= finished
            and type(reply) is dict and reply.keys() == keys):
        return None
    # The trial reports its own AGENTS.md blob id; this read runs no Git to verify its contents.
    rules = reply["rules"]
    if not (landing_history._oid(rules) and len(rules) == len(head)):
        return None
    pinned = dict(kind="selected", asked=asked, rules=rules, commit=head, tree=tree, command_sha256=digest)
    measured = verification_trial._measurement(reply, pinned)
    if measured is None:
        return None
    elapsed, whole = finished - began, ended - began
    if not (record.finite_number(elapsed) and record.finite_number(whole)):
        return None
    return measured, elapsed, whole, trial["late"] or finished > ended


def _compare(reference, measured, elapsed, whole, late):
    trial_outcome = measured["outcome"]
    if trial_outcome == "unknown":
        verdict, missed = "unknown", []
    else:
        seen = set(measured["labels"])
        missed = [label for label in reference["labels"] if label not in seen]
        if reference["outcome"] == "fail":
            verdict = ("miss" if trial_outcome == "pass" else "caught"
                       if reference["labels"] and measured["labels"] == reference["labels"] else "different")
        elif reference["clean"]:
            verdict = "agree" if trial_outcome == "pass" else "extra"
        else:
            verdict = "unknown"
    return dict(reference=reference, result=measured, elapsed=elapsed, whole_seconds=whole,
                late=late, verdict=verdict, missed=missed)


def _alert(raw, outcome, *, with_files=False):
    if type(raw) is not str or len(raw) > TEXT:
        return None
    try:
        data = json.loads(raw, object_pairs_hook=landing_history._unique)
    except (ValueError, RecursionError):
        return None
    if type(data) is not dict:
        return None
    version = data.pop("v", None)
    if type(version) is not int or version not in (1, 2):
        return None
    files = data.pop("files", None) if version == 2 else {}
    if (data.keys() != {"labels", "flaky", "attempts"}
            or not all(type(items) is list and len(items) <= landing_history._ALERT_ITEMS
                       for items in data.values())
            or outcome == "pass" and data["labels"]
            or not data["attempts"]
            or not all(type(n) is int and 1 <= n <= 16 for n in data["attempts"])):
        return None
    for hashes in (data["labels"], data["flaky"]):
        if (not all(type(h) is str and _SHA256.fullmatch(h) for h in hashes)
                or hashes != sorted(set(hashes))):
            return None
    if version == 2:
        if (type(files) is not dict or not files
                or not files.keys() <= set(data["labels"])
                or not all(type(h) is str and _SHA256.fullmatch(h) for h in files.values())
                or not files.keys().isdisjoint(files.values())):
            return None
    return {**data, "files": files} if with_files else data


def _place(value):
    return type(value) is str and value.strip() and "\0" not in value


def _repeats(rows, digest, began, ended, attempts):
    from . import gate

    shares = _split(rows, digest, began, ended, len(attempts))
    # The alert has counts but no share identities.
    if not shares or sorted(map(len, shares.values())) != sorted(attempts):
        return None
    places, repeats = set(), {}
    for share, runs in shares.items():
        previous, seconds = began, []
        for index, (code, rerun, narrow, requested, started, finished, place) in enumerate(runs):
            if (not all(type(n) is int for n in (code, rerun, narrow)) or not gate.ran_to_end(code)
                    or rerun != int(index > 0) or narrow != rerun or requested < previous
                    or len(runs) > 1 and code == 0):
                return None
            if narrow:
                if not _place(place) or finished <= started:
                    return None
                places.add(place)
                seconds.append(finished - started)
            previous = finished
        if seconds:
            repeats[share] = tuple(seconds)
    return repeats if len(places) == 1 else None


def _cost(split, head, digest, rows):
    from . import record

    place = rows[0][-3]
    if not _place(place):
        return None
    cpus = []
    seconds = peak = 0
    for *_, started, finished, machine, cpu, mb in rows:
        duration = finished - started
        if (machine != place or duration <= 0
                or not all(record.finite_number(n) and n > 0 for n in (cpu, mb))):
            return None
        cpus.append(cpu)
        seconds = max(seconds, duration)
        peak = max(peak, mb)
    return dict(split=split, head=head, commands=digest, place=place, box_cpu_seconds=math.fsum(cpus),
                max_box_cpu_seconds=max(cpus), max_seconds=seconds, peak_mb=peak)


def _replay(db, line):
    # Holds count toward the bound. A positive id is newer than any other, so it keeps the bound.
    return db.execute("SELECT rowid FROM landing_decisions INDEXED BY ak_landing_batch_replay "
                      f"WHERE line=? AND {landing_history.REPLAY} AND rowid>0 ORDER BY rowid DESC LIMIT ?",
                      (line, batch_replay.LIMIT)).fetchall()


def _newest(db, line, tree):
    for rowid, in _replay(db, line):
        # One row at a time: a value too long to load is no tree id, so it cannot hide an older match.
        with suppress(sqlite3.DataError):
            if db.execute("SELECT 1 FROM landing_decisions WHERE rowid=? AND decision='check' AND tree_sha=?",
                          (rowid, tree)).fetchone():
                return rowid
    return None


@contextmanager
def _snapshot():
    with closing(history._connect(readonly=True)) as db:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * TEXT)  # bytes for a full UTF-8 command
        # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
        db.set_progress_handler(True.__bool__, 50_000)
        db.execute("PRAGMA busy_timeout=0")
        db.execute("BEGIN")
        yield db


def _pieces(db, run, after, through, kind, head, limit, measures):
    # The index's implicit rowid bounds the search even on a run with many later retries.
    checks = db.execute(
        "SELECT repository_id, split_id, command, exit, rerun, narrow, "
        f"requested_at, started_at, finished_at{measures} FROM checks INDEXED BY checks_run_id "
        "WHERE run_id=? COLLATE BINARY AND rowid>? AND rowid<=? "
        "AND kind=? COLLATE BINARY AND tree=? COLLATE BINARY ORDER BY rowid LIMIT ?",
        (run, after, through, kind, head, limit + 1))
    rows = []
    for row in checks:
        # The byte limit allows four bytes per character. Reject oversized text before
        # retaining a whole split of it.
        if any(isinstance(value, (str, bytes)) and len(value) > TEXT for value in row):
            return None
        rows.append(row)
    return rows


def _recent(db, line, before=None, *, timed=False):
    if before is not None:
        # A run can sleep through the entire recent window.
        yield from db.execute(
            f"SELECT rowid FROM landing_decisions WHERE line=? COLLATE BINARY AND {landing_history._NON_PROBE} "
            "AND rowid>0 AND finished_at<=? ORDER BY rowid DESC LIMIT ?", (line, before, batch_replay.LIMIT))
        return
    indexes = {col[1] for col in db.execute("PRAGMA index_list(landing_decisions)")}
    if "ak_landing_non_probe" in indexes:
        yield from landing_history.recent_decisions(db, line)
        return
    # Older histories may index only holds and checks. Until the next pass builds the
    # line index, stream the rest within the snapshot's instruction budget. Once checks are `timed`,
    # a newer tip can refuse an older check, so both stream together, newest first.
    indexed = "ak_landing_batch_replay" in indexes and not timed
    if indexed:
        yield from _replay(db, line)
    yield from db.execute(
        "SELECT rowid FROM landing_decisions WHERE rowid>0 AND line=? COLLATE BINARY "
        "AND decision COLLATE BINARY IN (?, 'behind') ORDER BY rowid DESC LIMIT ?",
        (line, None if indexed else "check", batch_replay.LIMIT))


def suite_pass(line, repository, command, *, landed=False, before=None):
    """The latest recent landing or tip check that passed this project's whole suite on this line:
    `{"split": True}` when split, `{"split": False, "seconds": elapsed}` when whole, or None.
    With `landed`, only the landing check of a run that has finished counts.  With `before`, a
    run's id and when it joined the line, the pass must predate both the join and any valid start.
    None too where that latest pass ran whole and its times contradict the tests it ran: an older
    pass cannot answer for what the newest one left in doubt."""
    if not (type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
            and all(type(s) is str and len(s) <= TEXT and s.strip() and "\0" not in s
                    for s in (line, command))):
        return None
    digest = None if before else landing_history._command_digest([command])
    try:
        with _snapshot() as db:
            now = time.time()
            if before:
                run, joined = before
                start = db.execute("SELECT started_at FROM runs WHERE run_id=?", (run,)).fetchone()
                now = min(now, joined, start[0] if start and _moment(start[0]) else now)
            last = db.execute(landing_history._CHECKS_END).fetchone()[0]
            columns = {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}
            alert = "verification_alert" if "verification_alert" in columns else "NULL"
            timed = "timings_complete" in {col[1] for col in db.execute("PRAGMA table_info(checks)")}
            query = (
                "SELECT decision, run_id, members, batch_size, tree_sha, head_sha, verification_shadow, "
                f"started_at, finished_at, after_check, through_check, {alert} FROM landing_decisions "
                "WHERE rowid=? AND line=? COLLATE BINARY AND outcome='pass' COLLATE BINARY "
                "AND decision COLLATE BINARY IN ('check','behind')")
            for rowid, in _recent(db, line, now if before else None, timed=timed):
                # An oversized decision or piece disqualifies only its own attempt.
                with suppress(sqlite3.DataError):
                    row = db.execute(query, (rowid, line)).fetchone()
                    if row and (pieces := _passed_pieces(
                            db, row, line, repository, command, digest, last, now, landed, timed)):
                        if len(pieces) > 1:
                            return {"split": True}
                        *_, started, finished, trusted = pieces[0]
                        return {"split": False, "seconds": finished - started} if trusted else None
    except (OSError, sqlite3.Error, OverflowError, MemoryError, UnicodeError, TypeError):
        pass
    return None


def suite_passed(line, repository, command, *, landed=False, before=None, split_above=None):
    """Has one recent landing or tip check passed this project's whole suite on this line?  With
    `landed`, only the landing check of a run that has finished counts.  With `before`, a run's id
    and when it joined the line, the pass must predate both the join and any valid start.
    With `split_above`, the latest such pass must be split or take more than that many seconds."""
    found = suite_pass(line, repository, command, landed=landed, before=before)
    if found is None:
        return False
    if split_above is None or found["split"]:
        return True
    try:
        return found["seconds"] > split_above
    except TypeError:
        return False


def _passed_pieces(db, row, line, repository, command, digest, last, now, landed, timed):
    decision, run, members, size, tree, head, seal, began, ended, after, through, raw = row
    if not (type(members) is str and (batch := batch_replay._batch(members, size))
            and run in batch and run.strip()
            and (plan := landing_history.shadow_digest(seal, line, tree, head))
            and digest in (None, plan)
            and _moment(began) and batch_replay._in_order(began, ended, now)
            and type(after) is int and type(through) is int and 0 <= after < through <= last):
        return None
    if landed and decision != "check":
        return None
    if decision == "behind" and (len(json.loads(members)) != size or json.loads(seal)["base"] != tree):
        return None
    kind = "tip" if decision == "behind" else "landing"
    # Judged in SQL: a value too long to load would pass for a broken attempt and uncover an older one.
    trusted = ("CASE typeof(timings_complete) WHEN 'null' THEN 1 WHEN 'integer' THEN timings_complete=1 "
               "ELSE 0 END" if timed else "1")
    rows = _pieces(db, run, after, through, kind, head, PIECES, f", {trusted}, round")
    if not rows or len(rows) > PIECES or any(row[-1] is not None for row in rows):
        return None
    if raw is not None:
        evidence = _alert(raw, "pass")
        if not evidence or evidence["flaky"] or evidence["attempts"] != [1] * len(rows):
            return None
    # Unsplit commands carry the project on their run. Split pieces also name it directly.
    owner = db.execute("SELECT suite_repository_id FROM runs WHERE run_id=? COLLATE BINARY"
                       + (" AND finished_at IS NOT NULL" if landed else ""), (run,)).fetchone()
    if not owner or owner[0] not in (None, repository):
        return None
    # Reconstruct the sealed plan in execution order, counting each split once.
    commands, matched = [], None
    for split, group in groupby(rows, lambda row: row[1]):
        pieces = list(group)
        if split is None:
            for *piece, trusted, _ in pieces:
                if not _single(piece, owner[0], repository, began, ended):
                    return None
                commands.append(piece[2])
                if piece[2] == command:
                    matched = [(*piece, trusted)]
        else:
            pieces = [row[:-2] for row in pieces]
            match = _PIECE.fullmatch(pieces[0][2]) if type(pieces[0][2]) is str else None
            if not match or complete(pieces, landing_history._command_digest([match[2]]), began, ended) != (
                    repository, split, len(pieces)):
                return None
            commands.append(match[2])
            if match[2] == command:
                matched = pieces
    if commands.count(command) == 1 and landing_history._command_digest(commands) == plan:
        return matched
    return None


def _single(row, project, repository, began, ended):
    # history._started also sees a preceding chosen check on this head. Only a second
    # landing row inside this decision would establish that the suite itself ran twice.
    repo, split, cmd, code, rerun, narrow, requested, started, finished = row
    return ((project if repo is None else repo) == repository and split is None and _place(cmd)
            and all(type(flag) is int for flag in (code, rerun, narrow))
            and code == narrow == 0 and rerun in (0, 1)
            and batch_replay._in_order(began, requested, started, finished, ended))


def _read(decision_id, view, newest=None):
    """`view` of the decision `decision_id`, or of the one `newest`, a (line, tree), picks in the same read."""
    if not newest and (type(decision_id) is not int or decision_id <= 0):
        return None
    tip = view in ("tip", "repeats")
    decided, kind = ("behind", "tip") if tip else ("check", "landing")
    # Once validated, the alert survives even if the split proof exhausts its read budget.
    observation = compared = None

    def result(rows=None):
        if view == "repeats":
            return _repeats(rows, digest, began, ended, attempts) if rows else None
        split = None
        if rows:
            pieces = [row[:-3] for row in rows] if view == "cost" else rows
            split = complete(pieces, digest, began, ended)
        if view == "split":
            return split
        if observation is None:
            return None
        observation["clean"] = split is not None and len(observation["attempts"]) == split[2]
        if view == "cost":
            cost = _cost(split, head, digest, rows) if observation["clean"] else None
            return dict(cost, decision=decision_id) if cost and newest else cost
        if view == "comparison":
            return _compare(observation, *compared) if compared is not None else None
        return observation

    try:
        with _snapshot() as db:
            if newest:
                decision_id = _newest(db, *newest)
            # The lander adds these columns only when it first records each observation.
            extra = ("verification_alert, verification_forecast, verification_trial" if view == "comparison"
                     else "NULL, NULL, NULL" if view == "split" else "verification_alert, NULL, NULL")
            extra += ", members, batch_size" if tip else ", NULL, NULL"
            decision = db.execute(
                "SELECT line, run_id, tree_sha, head_sha, started_at, finished_at, "
                f"after_check, through_check, verification_shadow, outcome, {extra} "
                "FROM landing_decisions WHERE rowid=? AND decision=?", (decision_id, decided)).fetchone()
            if not decision:
                return None
            (line, run, tree, head, began, ended, after, through, seal, outcome, raw, forecast, trial,
             members, size) = decision
            digest = landing_history.shadow_digest(seal, line, tree, head)
            if not (digest and outcome in ("pass", "fail")
                    and type(run) is str and run.strip() and "\0" not in run
                    and _moment(began) and _moment(ended) and began <= ended
                    and type(after) is int and type(through) is int and 0 <= after < through):
                return None
            limit = PIECES
            measures = ", place, box_cpu_seconds, peak_mb" if view == "cost" else ""
            if view != "split":
                evidence = _alert(raw, outcome, with_files=tip)
                if evidence is None:
                    return None
                observation = dict(evidence, seal=seal, head_sha=head, outcome=outcome)
                if tip:
                    owed = batch_replay._batch(members, size)
                    # A tip adds nothing to its base, and `_batch` alone would drop earlier names.
                    if not (owed and run in owed and len(json.loads(members)) == size
                            and json.loads(seal)["base"] == tree):
                        return None
                    observation.update(line=line, started_at=began, finished_at=ended, members=owed)
                if view == "comparison":
                    compared = _trial(forecast, trial, head, tree, digest, began, ended)
                    if compared is None:
                        return None
                attempts = observation["attempts"]
                if view == "repeats":
                    if (outcome != "fail" or not observation["labels"] or observation["flaky"]
                            or attempts.count(3) < 2 or not set(attempts) <= {1, 3}):
                        return None
                    limit, measures = sum(attempts), ", place"
                elif outcome == "fail" or observation["flaky"] or max(attempts) > 1:
                    return result()
            elif outcome != "pass":
                return None
            rows = _pieces(db, run, after, through, kind, head, limit, measures)
        return result(rows)
    # A lone surrogate in a line cannot be bound.
    except (OSError, sqlite3.Error, OverflowError, MemoryError, UnicodeEncodeError):
        return result()
