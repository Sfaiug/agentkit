"""Observe one whole split suite run or one independent selection.

`complete` sees only the rows its caller supplies. `clean_split` supplies the sealed decision's
matching landing checks. `reference` also sees retries within a piece in the same snapshot.
These observations neither confirm defects nor authorize release.
"""

from contextlib import closing
import hashlib
import json
import math
import re
import sqlite3

from . import history, landing_history, suite_maintenance, verification_patterns

PIECES = 1024       # a larger set is refused unread, so its caller abstains
TEXT = 1 << 16      # maximum command or alert length
# One command, so no newline: a stored list holds one command a line.
_PIECE = re.compile(r"AK_SHARD=([0-9]+)/([0-9]+) ([^\n\0]+)")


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
    wholes, shares = set(), set()
    for row in rows:
        if not (type(row) is tuple and len(row) == 9):
            return None
        repository, split, command, *codes, requested, started, finished = row
        piece = type(command) is str and len(command) <= TEXT and _PIECE.fullmatch(command)
        if not (piece and type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
                and type(split) is str and re.fullmatch("[0-9a-f]{24}", split)
                and all(type(code) is int and code == 0 for code in codes)
                and all(map(_moment, (requested, started, finished)))
                and began <= requested <= started <= finished <= ended):
            return None
        share, count, suite = piece.groups()
        wholes.add((repository, split, count, suite))
        shares.add(share)
    (repository, split, count, suite), *others = wholes
    # Comparing with str(k) admits one spelling of each share and parses no number from text.
    if (others or count != str(len(rows)) or shares != {str(k) for k in range(1, len(rows) + 1)}
            or not suite.strip()      # a blank suite runs no command
            or hashlib.sha256(json.dumps([suite], separators=(",", ":")).encode()).hexdigest() != digest):
        return None
    return repository, split, len(rows)


def _moment(value):
    """Whether `value` is a positive time as SQLite gives one: an int, or a finite float."""
    return (type(value) is int or type(value) is float and math.isfinite(value)) and value > 0


def clean_split(decision_id):
    """(repository_id, split_id, N) for a sealed ordinary PASS with exactly one clean split."""
    return _read(decision_id, with_alert=False)


def reference(decision_id):
    """The sealed check's alert and whether every piece passed on its first attempt."""
    return _read(decision_id, with_alert=True)


def _alert(raw, outcome):
    if type(raw) is not str or len(raw) > TEXT:
        return None
    try:
        data = json.loads(raw, object_pairs_hook=landing_history._unique)
    except (ValueError, RecursionError):
        return None
    if type(data) is not dict:
        return None
    version = data.pop("v", None)
    if (type(version) is not int or version != 1 or data.keys() != {"labels", "flaky", "attempts"}
            or not all(type(items) is list and len(items) <= landing_history._ALERT_ITEMS
                       for items in data.values())
            or outcome == "pass" and data["labels"]
            or not data["attempts"]
            or not all(type(n) is int and 1 <= n <= 16 for n in data["attempts"])):
        return None
    for hashes in (data["labels"], data["flaky"]):
        if (not all(type(h) is str and re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
                or hashes != sorted(set(hashes))):
            return None
    return data


def _read(decision_id, *, with_alert):
    if type(decision_id) is not int or decision_id <= 0:
        return None
    # Once validated, the alert survives even if the split proof exhausts its read budget.
    observation = None
    try:
        with closing(history._connect(readonly=True)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * TEXT)  # bytes for a full UTF-8 command
            # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
            db.set_progress_handler(True.__bool__, 50_000)
            db.execute("PRAGMA busy_timeout=0")
            db.execute("BEGIN")
            # The lander adds this column only when it first records an alert.
            alert = "verification_alert" if with_alert else "NULL"
            decision = db.execute(
                "SELECT line, run_id, tree_sha, head_sha, started_at, finished_at, "
                f"after_check, through_check, verification_shadow, outcome, {alert} FROM landing_decisions "
                "WHERE rowid=? AND decision='check'", (decision_id,)).fetchone()
            if not decision:
                return None
            line, run, tree, head, began, ended, after, through, seal, outcome, raw = decision
            digest = landing_history.shadow_digest(seal, line, tree, head)
            if not (digest and outcome in ("pass", "fail")
                    and type(run) is str and run.strip() and "\0" not in run
                    and _moment(began) and _moment(ended) and began <= ended
                    and type(after) is int and type(through) is int and 0 <= after < through):
                return None
            if with_alert:
                evidence = _alert(raw, outcome)
                if evidence is None:
                    return None
                observation = dict(evidence, seal=seal, head_sha=head, outcome=outcome, clean=False)
                if outcome == "fail" or observation["flaky"] or max(observation["attempts"]) > 1:
                    return observation
            elif outcome != "pass":
                return None
            # The index's implicit rowid bounds the search even on a run with many later retries.
            checks = db.execute(
                "SELECT repository_id, split_id, command, exit, rerun, narrow, "
                "requested_at, started_at, finished_at FROM checks INDEXED BY checks_run_id "
                "WHERE run_id=? AND rowid>? AND rowid<=? AND kind='landing' AND tree=? LIMIT ?",
                (run, after, through, head, PIECES + 1))
            rows = []
            for row in checks:
                # The byte limit allows four bytes per character. Reject oversized text before
                # retaining a whole split of it.
                if any(isinstance(value, (str, bytes)) and len(value) > TEXT for value in row):
                    return observation
                rows.append(row)
        split = complete(rows, digest, began, ended)
        if observation is None:
            return split
        observation["clean"] = split is not None and len(observation["attempts"]) == split[2]
        return observation
    except (OSError, sqlite3.Error, OverflowError, MemoryError):
        return observation
