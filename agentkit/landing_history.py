"""One decision to hold or check a stack. Only a later verdict can blame a run.

`members` lists the integrated runs and any later runs sharing their answer.
The last `batch_size` share this decision. Only a `check` tests the stack whole.
Its pieces are the landing checks under `run_id` on `head_sha` (checks.tree) with
after_check < rowid <= through_check. Other stacks can run between those bounds.

A `behind` decision uses the same bounds for the whole default branch suite's
`tip` pieces. It lists the merges owed a check before the fetch. The result
applies only to the commit checked. Its seal and alert keep what that run saw,
with the tip as both base and subject. No reader of a `check` counts them.

`unanswered_window(db, line, until)` finds two unanswered narrowings each followed
by a passing whole check in the caller's snapshot. Its rowids are candidates only.
`missing_selection` verifies the two selections and whole splits on growing stacks.
Silence on a selection says nothing about which tests ran or how they turned out.
"""

from collections.abc import Mapping, Set
from contextlib import closing, contextmanager, suppress
from decimal import Decimal
from fractions import Fraction
import hashlib
from itertools import chain, count, zip_longest
import json
import math
import re
import sqlite3
from statistics import median
import time
from types import SimpleNamespace

from . import (batch_replay, config, delivery_latency, gitcall, history, record, suite_maintenance,
               suite_times, verification_delta, verification_patterns)

_ALERT_ITEMS = 1024
_ATTEMPTS = 16
_TEST_BYTES = 4096
_PAYLOAD_BYTES = 64 * 1024
REPLAY = "decision IN ('hold','check')"
_REPLAY_INDEX = ("CREATE INDEX IF NOT EXISTS ak_landing_batch_replay "
                 f"ON landing_decisions(line) WHERE {REPLAY}")
# Bound indexed keys too: SQLite compares B-tree keys outside SQLITE_LIMIT_LENGTH.
# UTF-16 doubles ASCII, so an accepted line takes at most 2 * _TEST_BYTES bytes.
_NON_PROBE = ("decision IS NOT 'probe' COLLATE BINARY AND typeof(line)='text' "
              f"AND length(CAST(line AS BLOB))<={2 * _TEST_BYTES}")
_WINDOW_INDEX = ("CREATE INDEX IF NOT EXISTS ak_landing_non_probe "
                 f"ON landing_decisions(line) WHERE {_NON_PROBE}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS landing_decisions (
    line TEXT,
    run_id TEXT,
    tree_sha TEXT,
    head_sha TEXT,
    members TEXT,
    batch_size INTEGER,
    decision TEXT,
    started_at REAL,
    finished_at REAL,
    outcome TEXT,
    after_check INTEGER,
    through_check INTEGER
)
"""


_EXPLAIN = count()


def _index_only(db, bounds, args, *extra):
    # IF NOT EXISTS checks only the name. With the right index SQLite can return
    # rowids directly. A Column instruction means it must filter or sort rows.
    # Refresh any external schema change and give EXPLAIN a fresh SQL string so
    # Python's statement cache cannot serve a plan from an older index.
    db.execute("SELECT 1 FROM landing_decisions WHERE 0").fetchall()
    tag = next(_EXPLAIN)
    for query, params in ((bounds, args), *extra):
        plan = db.execute(f"EXPLAIN /*{tag}*/ SELECT rowid " + query, params)
        if any(op[1] in ("Column", b"Column") for op in plan):
            return False
    return True


def _observe(db, row, stack, now):
    if "batch_estimate" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
        db.execute("ALTER TABLE landing_decisions ADD COLUMN batch_estimate TEXT")
    db.execute(_REPLAY_INDEX)
    # Statistics from when there was only one line can favor scanning every line.
    line, *_, ready = stack
    bounds = ("FROM landing_decisions INDEXED BY ak_landing_batch_replay "
              f"WHERE {REPLAY} AND line=? AND rowid<? ORDER BY rowid DESC LIMIT ?")
    args = line, row, batch_replay.LIMIT
    if not _index_only(db, bounds, args):
        return
    rows = db.execute("SELECT decision, members, batch_size, started_at, finished_at, outcome "
                      + bounds, args).fetchall()
    rows.reverse()
    estimate = batch_replay.estimate(rows, ready, now)
    if estimate is not None:
        db.execute(
            "UPDATE landing_decisions SET batch_estimate=? WHERE rowid=? AND decision='hold' "
            "AND line=? AND run_id=? AND tree_sha=? AND members=? AND batch_size=? "
            "AND started_at=? AND batch_estimate IS NULL",
            (json.dumps(estimate, allow_nan=False), row, *stack, now))


_CHECKS_END = "SELECT COALESCE(MAX(rowid), 0) FROM checks"


def _check_bound(db):
    # Bind the same value to the decision and its alert, even if a trigger adds another check.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    return db.execute(_CHECKS_END).fetchone()[0]


def _checks_mark():
    try:
        with closing(history._connect(readonly=True)) as db:
            row = db.execute(_CHECKS_END).fetchone()
    except Exception:
        return None
    return row[0] if row and type(row[0]) is int else None


_CHECK_ROW = ("WHERE rowid=? AND line IS ?{0} AND run_id IS ?{0} AND tree_sha IS ?{0} AND members IS ?{0} "
              "AND batch_size IS ? AND head_sha IS ?{0} AND decision='{1}'{0} AND started_at=? ")
_CHECK = _CHECK_ROW.format("", "check")
_OPEN = _CHECK_ROW + "AND finished_at IS NULL AND outcome IS NULL AND through_check IS NULL "
_BOUNDS = "AND after_check=? AND through_check=? AND after_check<=through_check"


def _record_maintenance(db, payload, row, stack, head, started, finished, after, through):
    where = _CHECK + "AND finished_at=? AND outcome='pass' " + _BOUNDS
    args = (row, *stack, head, started, finished, after, through)
    added = False
    if "maintenance" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
        # Acquire the write lock before checking and migrating so a first report is atomic.
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if "maintenance" not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
            if not db.execute(f"SELECT 1 FROM landing_decisions {where}", args).fetchone():
                return
            db.execute("ALTER TABLE landing_decisions ADD COLUMN maintenance TEXT")
            added = True
    if db.execute(f"UPDATE landing_decisions SET maintenance=? {where} AND maintenance IS NULL",
                  (payload, *args)).rowcount:
        # SQLITE_FULL while building the optional index can roll back the whole transaction.
        db.commit()
        db.execute(_REPLAY_INDEX)
    elif added:
        db.rollback()


_REPORT = {"repository_id", "suite", "total", "pieces", "files"}
# Git refuses a .git component in any ASCII case; .g\u0131t and .G\u0130T are ordinary names.
_GIT_DIR = re.compile(r"(?:^|/)\.git(?:/|\Z)", re.I | re.A)


def _oid(value):
    return (type(value) is str and len(value) in (40, 64)
            and not value.strip("0123456789abcdef") and value.strip("0") != "")


def _seconds(value):
    # suite_times.inventory reads every time as a float, and JSON writes a float back as one.
    return type(value) is float and 0 < value < math.inf


def _unique(pairs):
    if len(data := dict(pairs)) < len(pairs):
        raise ValueError("a repeated key has two readings")
    return data


def _text(raw, encoding):
    try:
        return raw.decode(encoding) if type(raw) is bytes else None
    except (LookupError, ValueError):
        return None


def _parse_maintenance(raw, encoding, repository, suite, tree_sha, head_sha):
    """({path: (blob, seconds)}, total, pieces) from a passing check's stored timing report, or
    None unless every part is usable. A blob is only a claim until Git finds it at its path."""
    try:
        data = json.loads(text, object_pairs_hook=_unique) if (text := _text(raw, encoding)) else None
    except (ValueError, RecursionError):
        return None
    ids = tree_sha, head_sha
    if (type(data) is not dict or data.keys() != _REPORT
            or data["repository_id"] != repository or data["suite"] != suite
            or not all(map(_oid, ids)) or len(tree_sha) != len(head_sha) or tree_sha == head_sha
            or not _seconds(total := data["total"])
            or type(pieces := data["pieces"]) is not int or pieces < 2
            or type(data["files"]) is not list):
        return None
    files = {}
    for entry in data["files"]:
        if type(entry) is not list or len(entry) != 3:
            return None
        path, blob, seconds = entry
        if (type(path) is not str or path in files or not suite_maintenance._file(path)
                or _GIT_DIR.search(path) or not _oid(blob) or len(blob) != len(tree_sha)
                or blob in ids or not _seconds(seconds)
                # inventory times only a name a PASS line carries whole: none holding whitespace.
                or not suite_times.PASSED.fullmatch(suite_times.passed(path, 0))):
            return None
        files[path] = blob, seconds
    # _file refuses NUL, which sorts before every character: a file then sorts right before
    # anything inside it, even with a sibling such as a- between a and a/item.
    ordered = sorted(path.replace("/", "\0") for path in files)
    if any(inner.startswith(outer + "\0") for outer, inner in zip(ordered, ordered[1:])):
        return None
    # The total is suite_times.inventory's one math.fsum of every time the pieces printed, their
    # exact sum rounded once; the same of only some of those times can never come out larger.
    try:
        return (files, total, pieces) if math.fsum(s for _, s in files.values()) <= total else None
    except OverflowError:
        return None


def _suite(line, repository, command, since, until):
    if (all(type(name) is str and name.strip() and "\0" not in name for name in (line, command))
            and type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
            and batch_replay._in_order(since, until)):
        return hashlib.sha256(command.encode()).hexdigest()


_CLOCKS = (
    "CASE WHEN typeof(started_at) IN ('integer', 'real') THEN started_at END, "
    "CASE WHEN typeof(finished_at) IN ('integer', 'real') THEN finished_at END")


def unanswered_window(db, line, until):
    """Four rowids in insertion order, or None unless the latest four non-probes
    started by `until` are two narrow/unanswered, check/pass pairs, finished in
    order by then. Only the last batch_replay.LIMIT non-probes on `line` are visible."""
    try:
        if not (type(line) is str and len(line) <= _TEST_BYTES and line.strip() and "\0" not in line
                and len(line.encode()) <= _TEST_BYTES and batch_replay._in_order(0, until) and until > 0):
            return None
        with _bounded(db) as cursor:
            return _window(cursor, line, until)
    except (OverflowError, UnicodeError, sqlite3.Error):
        return None


@contextmanager
def _bounded(db):
    # Older SQLite has no octet_length(). Bound even values loaded for comparison.
    limit = db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    text_factory = db.text_factory
    try:
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(limit, _PAYLOAD_BYTES))
        db.text_factory = str
        with closing(db.cursor()) as cursor:
            cursor.row_factory = None
            yield cursor
    finally:
        db.text_factory = text_factory
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limit)


def _guard(cursor, table, needed):
    cols = [col[1] for col in cursor.execute(f"PRAGMA table_info({table})")]
    if any(not name or "\0" in name for name in cols):
        return None
    lower = {name.lower(): idx for idx, name in enumerate(cols)}
    if not set(needed) <= lower.keys():
        return None
    last = max(lower[name] for name in needed)
    if last > 32:
        return None
    # Touch preceding columns in storage order so SQLITE_LIMIT_LENGTH rejects an
    # oversized field before SQLite walks its overflow pages to reach later ones.
    return ", ".join('"' + name.replace('"', '""') + '" IS NULL' for name in cols[:last])


def recent_decisions(cursor, line):
    """Newest non-probe decision ids on this line, bounded before loading any evidence."""
    source = "FROM landing_decisions INDEXED BY ak_landing_non_probe "
    bounds = f"{source}WHERE line=? COLLATE BINARY AND {_NON_PROBE} AND rowid>0 ORDER BY rowid DESC LIMIT ?"
    args = line, batch_replay.LIMIT
    # Check the partial predicate without line=? too: equality lets SQLite lift
    # key checks onto the bound parameter and hide an unbounded index.
    if not _index_only(cursor, bounds, args, (f"{source}WHERE {_NON_PROBE}", ())):
        return []
    return cursor.execute("SELECT rowid " + bounds, args).fetchall()


def _window(cursor, line, until):
    guard = _guard(cursor, "landing_decisions", ("line", "decision", "started_at", "finished_at", "outcome"))
    if not guard:
        return None
    row_sql = (f"SELECT {guard}, {_CLOCKS}, decision=? COLLATE BINARY AND outcome=? COLLATE BINARY "
               "FROM landing_decisions WHERE rowid=?")
    expected = (("check", "pass"), ("narrow", "unanswered")) * 2
    found, before = [], until
    # Fetch only ids up front. An oversized older record must leave a newer pair intact.
    for rowid, in recent_decisions(cursor, line):
        started, finished, matches = cursor.execute(row_sql, (*expected[len(found)], rowid)).fetchone()[-3:]
        if not record.finite_number(started) or started <= 0:
            return None
        if started > until:
            continue
        if not matches or not batch_replay._in_order(started, finished, before):
            return None
        found.append(rowid)
        before = started
        if len(found) == len(expected):
            return tuple(reversed(found))
    return None


def missing_selection(db, line, repository, command, tree, until):
    """Newest then earlier (whole decision rowid, wall seconds), or None without two
    unanswered selections followed by clean passes within batch_replay.WINDOW."""
    try:
        if not (_oid(tree) and type(repository) is str and re.fullmatch("[0-9a-f]{12}", repository)
                and type(command) is str and len(command) <= _PAYLOAD_BYTES and command.strip()
                and "\0" not in command and len(command.encode()) <= _PAYLOAD_BYTES):
            return None
        # Keep a read open across both observations even outside a caller transaction.
        with closing(db.execute(_CHECKS_END)) as end:
            end.row_factory = None
            ids = unanswered_window(db, line, until)
            if not ids:
                return None
            with _bounded(db) as cursor:
                result = _selection(cursor, ids, line, repository, command, tree, until)
            if result:
                through, observations = result
                if through <= end.fetchone()[0]:
                    return observations
    except (OverflowError, UnicodeError, sqlite3.Error):
        return None


def _landing_checks(cursor, match, evidence, run, head, after, through):
    from . import verification_result

    # Count this run's rows before filtering. The command precedes tree on disk,
    # so guard even the lookup before comparing commits.
    ids = cursor.execute(
        f"SELECT {match}, rowid, kind='landing' COLLATE BINARY AND tree=? COLLATE BINARY "
        "FROM checks INDEXED BY checks_run_id WHERE run_id=? COLLATE BINARY "
        "AND rowid>? AND rowid<=? ORDER BY rowid LIMIT ?",
        (head, run, after, through, verification_result.PIECES + 1)).fetchall()
    if len(ids) > verification_result.PIECES:
        return None
    rows = []
    for *_, rowid, matches in ids:
        if matches:
            row = cursor.execute(evidence, (rowid,)).fetchone()[-9:]
            # Only the command can be long. Reject oversized or mistyped values
            # before retaining a split's worth of them.
            if (type(row[2]) is not str or len(row[2].encode()) > verification_result.TEXT
                    or any(v is not None and (type(v) is not str or len(v) > _TEST_BYTES) for v in row[:2])
                    or not all(map(record.finite_number, row[3:]))):
                return None
            rows.append(row)
    return rows


def _unanswered(rows, command, began, ended):
    if not rows or not 2 <= len(rows) <= _ATTEMPTS:
        return False
    for index, row in enumerate(rows):
        if (row[:6] != (None, None, command, 1, int(index > 0), 0)
                or not all(type(flag) is int for flag in row[3:6])
                or not batch_replay._in_order(began, *row[6:], ended)):
            return False
        began = row[-1]
    return True


def _prefix(members, size, run, earlier):
    # _batch takes the last size names. Here the entire stack must be that batch.
    if (type(members) is str and len(members.encode()) <= _PAYLOAD_BYTES
            and type(size) is int and len(earlier) < size <= _ALERT_ITEMS
            and (names := batch_replay._batch(members, size)) and len(json.loads(members)) == size
            and names[-1] == run and names[:len(earlier)] == earlier
            and all(name.strip() and len(name.encode()) <= _TEST_BYTES for name in names)):
        return names


def _selection(cursor, ids, line, repository, command, tree, until):
    from . import verification_result

    decision = ("run_id, tree_sha, head_sha, members, batch_size, started_at, finished_at, "
                "after_check, through_check, verification_shadow")
    fields = "repository_id, split_id, command, exit, rerun, narrow, requested_at, started_at, finished_at"
    guard = _guard(cursor, "landing_decisions", decision.split(", "))
    match = _guard(cursor, "checks", ("run_id", "kind", "tree"))
    checks = _guard(cursor, "checks", fields.split(", "))
    if not guard or not match or not checks or not _checks_index(cursor):
        return None
    sql = f"SELECT {guard}, {decision} FROM landing_decisions WHERE rowid=?"
    evidence = f"SELECT {checks}, {fields} FROM checks WHERE rowid=?"
    digest = _command_digest([command])
    prefix, previous, result = (), 0, []
    heads, trees, bases, splits = set(), set(), set(), set()
    for narrow, whole in zip(ids[::2], ids[1::2]):
        first, second = (cursor.execute(sql, (i,)).fetchone()[-10:] for i in (narrow, whole))
        run, candidate, head, members, size, began, ended, after, through, seal = second
        started, finished, lower, upper, planned = first[5:]
        if (first[:5] != second[:5] or type(first[4]) is not int or planned is not None
                or started < until - batch_replay.WINDOW
                or not all(type(n) is int for n in (lower, upper, after, through))
                or not previous <= lower < upper <= after < through
                or not (prefix := _prefix(members, size, run, prefix))
                or shadow_digest(seal, line, candidate, head) != digest or len(candidate) != len(tree)):
            return None
        attempts = _landing_checks(cursor, match, evidence, run, head, lower, upper)
        if not _unanswered(attempts, command, started, finished):
            return None
        pieces = _landing_checks(cursor, match, evidence, run, head, after, through)
        split = verification_result.complete(pieces, digest, began, ended)
        if not split or split[0] != repository:
            return None
        previous = through
        heads.add(head)
        trees.add(candidate)
        bases.add(json.loads(seal)["base"])
        splits.add(split[1])
        result.append((whole, ended - began))
    if candidate == tree and len(heads) == len(trees) == len(splits) == 2 and heads.isdisjoint(trees | bases):
        return previous, tuple(reversed(result))


# Decode text only when needed. Unreadable older rows must leave newer evidence intact,
# and spend must work with any text_factory. The known text gives SQLite's encoding.
_EVIDENCE = (
    f"{_CLOCKS}, rowid, CAST('a' AS BLOB), "
    "CASE typeof(after_check) WHEN 'integer' THEN after_check END, "
    "CASE typeof(through_check) WHEN 'integer' THEN through_check END, "
    "CASE typeof(tree_sha) WHEN 'text' THEN CAST(tree_sha AS BLOB) END, "
    "CASE typeof(head_sha) WHEN 'text' THEN CAST(head_sha AS BLOB) END, "
    "CASE typeof(maintenance) WHEN 'text' THEN CAST(maintenance AS BLOB) END")


def spend(db, line, repository, command, since, until):
    """{path: (blob, [(decision rowid, tree_sha, seconds, total, pieces), ...])} of each file timed
    with one blob on at least two trees in a row by the latest passing full checks of `line` that
    finished in [since, until), newest first and only the newest check of a tree. It reads the last
    batch_replay.LIMIT of them from `db` and stops at the first without a usable report of
    `command` in `repository`, or whose Git objects contradict a newer one's. A file it returns
    is worth a look; that is no proof a test can be skipped or retired."""
    try:
        if not (suite := _suite(line, repository, command, since, until)):
            return {}
        with closing(db.cursor()) as cursor:
            cursor.row_factory = None
            rows = cursor.execute(
                f"SELECT {_EVIDENCE} "
                "FROM landing_decisions WHERE line=? AND decision='check' AND outcome='pass' "
                "AND finished_at>=? AND finished_at<? ORDER BY finished_at DESC, rowid DESC LIMIT ?",
                (line, since, until, batch_replay.LIMIT)).fetchall()
    # Also a bound too large for SQLite, no table, or no column for a report yet.
    except (OverflowError, UnicodeEncodeError, sqlite3.Error):
        return {}
    return _streak(rows, repository, suite)


def _streak(rows, repository, suite):
    found, counted, roles = {}, 0, {}
    for started, finished, rowid, probe, after, through, tree, head, raw in rows:
        encoding = {b"a": "utf-8", b"a\0": "utf-16-le", b"\0a": "utf-16-be"}[probe]
        tree, head = _text(tree, encoding), _text(head, encoding)
        report = _parse_maintenance(raw, encoding, repository, suite, tree, head)
        if not (report and batch_replay._in_order(0, started, finished)
                and type(after) is int and type(through) is int and 0 <= after <= through - report[2]):
            break
        files, total, pieces = report
        # Git names an object by its content, so one name is one kind of object, and a commit
        # has one tree. A check under another hash width shares no blob, so ends every streak.
        named = {tree: "tree", head: ("commit", tree), **{blob: "blob" for blob, _ in files.values()}}
        repeated = tree in roles
        if any(roles.setdefault(name, kind) != kind for name, kind in named.items()):
            break
        if repeated:
            continue
        if not counted:
            found = {path: (blob, []) for path, (blob, _) in files.items()}
        # A streak goes on while each tree counted so far timed its file with the same blob.
        for path, (blob, seen) in found.items():
            if len(seen) == counted and path in files and files[path][0] == blob:
                seen.append((rowid, tree, files[path][1], total, pieces))
        counted += 1
    return {path: (blob, seen) for path, (blob, seen) in found.items() if len(seen) > 1}


def _shadow_identity(line, tree, head, base, candidate):
    return (type(line) is str and line.strip() and "\0" not in line
            and _oid(base) and _oid(tree) and _oid(head)
            and type(candidate) is str and candidate == tree
            and len(base) == len(tree) == len(head) and head not in (base, tree))


def _command_digest(commands):
    return hashlib.sha256(json.dumps(commands, separators=(",", ":")).encode()).hexdigest()


def _shadow_payload(line, tree, head, shadow):
    """Compact JSON {v:1,base,tree,commands} for a whole check, or None on invalid input."""
    if type(shadow) is not tuple or len(shadow) != 3:
        return None
    base, candidate, checks = shadow
    if not _shadow_identity(line, tree, head, base, candidate) or type(checks) is not tuple:
        return None
    # Only exact tuples of exact strings are hashed: mutable lists can change before dispatch,
    # and arbitrary generators can exhaust before execution or deadlock under the history lock.
    ordered = list(checks)
    if not all(type(cmd) is str and cmd.strip() and "\0" not in cmd for cmd in ordered):
        return None
    for cmd in ordered:
        cmd.encode()
    digest = _command_digest(ordered)
    return json.dumps({"v": 1, "base": base, "tree": tree, "commands": digest},
                      separators=(",", ":"), allow_nan=False)


def shadow_digest(raw, line, tree, head):
    """The planned command digest if the seal agrees with the recorded stack."""
    try:
        data = json.loads(raw, object_pairs_hook=_unique) if type(raw) is str else None
    except (ValueError, RecursionError):
        return None
    if (type(data) is dict and data.keys() == {"v", "base", "tree", "commands"}
            and type(data["v"]) is int and data["v"] == 1
            and _shadow_identity(line, tree, head, data["base"], data["tree"])
            and type(data["commands"]) is str and re.fullmatch("[0-9a-f]{64}", data["commands"])):
        return data["commands"]


def _record_verification_shadow(db, row, stack, head, started, payload, decision):
    """Attach planned check inputs in a nonwaiting transaction under the start writer lock."""
    where = _OPEN.format("", decision) + "AND after_check IS NOT NULL"
    return _attach(db, "verification_shadow", payload, where, (row, *stack, head, started))


def _checks_index(db):
    keys = db.execute("SELECT name, coll FROM pragma_index_xinfo('checks_run_id') WHERE key")
    return keys.fetchall() == [("run_id", "BINARY")]


def _focus(db, run_id, head, after, started):
    """Observed work predicting green, or None unless both kinds ran and all were clean."""
    # Only a key of run_id alone can seek both the run and its rowid bound. Count from
    # the index before filtering so even unrelated checks in this run cost at most 129 rows.
    window = "FROM checks INDEXED BY checks_run_id WHERE run_id=?1 COLLATE BINARY AND rowid<=?2"
    if (not _checks_index(db)
            or db.execute(f"SELECT 1 {window} LIMIT 1 OFFSET 128", (run_id, after)).fetchone()):
        return None
    # Filter in SQLite before loading any clocks. Another head or kind can have unreadable data.
    rows = db.execute(
        "SELECT kind, exit, rerun, narrow, requested_at, started_at, finished_at "
        f"{window} AND kind COLLATE BINARY IN ('rules','done-when') AND tree=?3 COLLATE BINARY",
        (run_id, after, head))
    kinds, seconds = set(), []
    for kind, code, rerun, narrow, requested, began, finished in rows:
        if (not all(type(flag) is int and flag == 0 for flag in (code, rerun, narrow))
                or not batch_replay._in_order(requested, began, finished, started) or requested <= 0):
            return None
        kinds.add(kind)
        seconds.append(finished - requested)
    return math.fsum(seconds) if len(kinds) == 2 else None


def _attach(db, column, payload, where, args, kind="TEXT"):
    """Attach once without waiting. Compute deferred observations under the same write lock."""
    saved = db.execute("PRAGMA busy_timeout").fetchone()
    started_tx = added = False
    try:
        db.execute("PRAGMA busy_timeout=0")
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
            started_tx = True
        if callable(payload):
            payload = payload(db)
            if payload is None:
                if started_tx:
                    db.rollback()
                return
        if column not in {col[1] for col in db.execute("PRAGMA table_info(landing_decisions)")}:
            if not db.execute(f"SELECT 1 FROM landing_decisions {where}", args).fetchone():
                if started_tx:
                    db.rollback()
                return
            db.execute(f"ALTER TABLE landing_decisions ADD COLUMN {column} {kind}")
            added = True
        if db.execute(
                f"UPDATE landing_decisions SET {column}=? {where} "
                f"AND {column} IS NULL", (payload, *args)).rowcount == 1:
            db.commit()
            return payload
        elif started_tx or added:
            db.rollback()
    except BaseException:
        if started_tx or added:
            with suppress(Exception):
                db.rollback()
        raise
    finally:
        if saved is not None:
            with suppress(Exception):
                db.execute(f"PRAGMA busy_timeout={int(saved[0])}")


def _digests(names):
    found = set()
    for name in names:
        if (type(name) is not str or len(name) > _TEST_BYTES or not name.strip() or "\0" in name
                or len(raw := name.encode()) > _TEST_BYTES):
            raise ValueError("invalid test name")
        found.add(hashlib.sha256(raw).hexdigest())
    return sorted(found)


def _label(name):
    """Whether a sample can name `name` as one file, on one line, outside Git's own."""
    return (bool(name.strip()) and suite_maintenance._file(name) and name.splitlines() == [name]
            and not _GIT_DIR.search(name) and len(name.encode()) <= _TEST_BYTES)


def _related(ranked, prices, budget):
    remaining = Decimal(budget)
    chosen = []
    for name in ranked:
        cost = Decimal(str(prices[name]))
        if cost <= remaining:
            chosen.append(name)
            remaining -= cost
            if len(chosen) == verification_patterns.MAX_OUTPUT:
                break
    return chosen


def _runs(commands, stack):
    """The runs a stack's one split-capable command decides, or ()."""
    from . import gate
    if not stack or len(commands) != 1 or not gate.names_shard(commands[0]):
        return ()
    members, size = stack[1]
    return batch_replay._batch(json.dumps(members), size) or ()


def _additions(delta, prices, commands, stack):
    """Every added file nobody has timed, or None unless they likely fit together. What a typical
    file took only admits them: the panel gives no time, as none was measured."""
    names = delta["unpriced"]
    if (not 0 < len(names) <= verification_patterns.MAX_OUTPUT or not all(map(_label, names))
            or not _runs(commands, stack)):
        return None
    typical = median(Fraction(str(cost)) for cost in prices.values())
    if typical * len(names) > min(delivery_latency.TARGETS):
        return None
    return tuple(names), {"files": _digests(names), "scope": "additions"}


def _alert_files(prices, commands, stack):
    """Resolve the latest overlapping decision's nonflaky files together or ignore the alert."""
    from . import verification_repair
    if not (runs := _runs(commands, stack)):
        return ()
    alerts = verification_repair.overlap(stack[0], runs, commands[0], time.time(), files=True)
    if not alerts:
        return ()
    known = {hashlib.sha256(name.encode()).hexdigest(): name for name in prices}
    if not known.keys() >= set(alerts):
        return ()
    names = tuple(known[alert] for alert in alerts)
    return names if all(map(_label, names)) else ()


def _sample(delta, impact, prices, split=None, *, commands=(), stack=None, partial=()):
    """Keep mandatory files together. Only independently verified alerts can stand alone
    after a priced removal. A shared label costs at least what all its pieces spent."""
    hint, shared = split or (None, {})
    budget = Fraction(str(min(delivery_latency.TARGETS)))

    def cost(name):
        # Even a tiny excess over the target must survive summing the decimal prices.
        return Fraction(str(max(prices[name], shared.get(name, 0))))

    def required_cost(names):
        if len(names) > verification_patterns.MAX_OUTPUT:
            return None
        total = sum((cost(name) for name in names if name in prices), Fraction(0))
        return total if total <= budget else None

    chosen = {} if partial else dict.fromkeys((*delta["names"], *delta["unpriced"]))
    known = required_cost(chosen)
    alerts, matches, scope = (), (), None
    if partial:
        alerts, scope = partial, "partial"
    elif known is None:
        # Without the change's own files an ordinary repair must fit in full.
        if not all(map(_label, chosen)):
            return None
        chosen = dict.fromkeys(_alert_files(prices, commands, stack))
        known = required_cost(chosen)
        if known is None or not chosen:
            # The impact scan already proved every changed file's blob.
            return _additions(delta, prices, commands, stack)
        scope = "repair"
    elif impact.get("limited"):
        scope = "direct"
    elif len(chosen) < verification_patterns.MAX_OUTPUT:
        alerts = _alert_files(prices, commands, stack)
        matches = zip_longest(impact["related"], impact["patterns"])

    ranked = sorted(alerts, key=lambda name: (cost(name), name))
    for name in chain(ranked, chain.from_iterable(matches)):
        if len(chosen) == verification_patterns.MAX_OUTPUT:
            break
        if name is None or name in chosen:
            continue
        if known + (spent := cost(name)) <= budget:
            chosen[name] = None
            known += spent
    if not chosen or not all(map(_label, chosen)):
        return None
    panel = {"files": _digests(chosen), "known_seconds": float(known)}
    if hint:
        panel["split_hint"] = hint
    if scope:
        panel["scope"] = scope
    return tuple(chosen), panel


def _snapshot(scratch, base, commands):
    """(SHA-256 of its exact bytes, its parsed object) of the snapshot suite_maintenance._keep
    saved, if it is this checkout's repository's split of `base` by the one planned command and
    each label names one file; None for any other, or any doubt about it."""
    if len(commands) != 1:
        return None
    try:
        repository = gitcall.repository_ids(scratch, strict=True)[1]
        raw = config.read_regular(suite_maintenance._snapshot(repository), verification_delta.LIMIT + 1)
        if len(raw) > verification_delta.LIMIT:
            return None
        data = json.loads(raw.decode(), object_pairs_hook=_unique)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None
    want = {"v": 1, "repository_id": repository, "tree": base,
            "suite": hashlib.sha256(commands[0].encode()).hexdigest()}
    # true and 1.0 equal 1, yet no writer of version 1 says either.
    if not (type(data) is dict and data.keys() == {*want, "pieces", "single", "shared"}
            and all(type(data[key]) is type(value) and data[key] == value for key, value in want.items())
            and type(single := data["single"]) is dict and type(shared := data["shared"]) is dict
            and all(type(pair) is list and len(pair) == 2 for pair in shared.values())
            and suite_maintenance._usable(single, shared, data["pieces"])
            and all(map(_label, (*single, *shared)))):
        return None
    return hashlib.sha256(raw).hexdigest(), data


def _split(scratch, base, commands):
    """`_snapshot`'s SHA-256 and {label: seconds all its pieces spent}, or None without shared labels."""
    digest, data = _snapshot(scratch, base, commands) or (None, {})
    shared = data.get("shared")
    return (digest, {label: cost for label, (_, cost) in shared.items()}) if shared else None


def _forecast(scratch, base, tree, commands=(), *, with_names=False, stack=None):
    """Price independent comparisons before any command can change the timing record.
    With `stack`, the (line, batch) being checked, a repair or all unpriced additions can
    stand in when the direct sample is too large or a priced file was removed."""
    started = time.monotonic()
    none = (None, None) if with_names else None
    raw = suite_times.handed(scratch, limit=verification_delta.LIMIT, ref=None)
    if not raw:
        return none
    prices = suite_times.read(raw)
    # read discards invalid entries. A partial record could turn a priced addition into an unpriced one.
    if (not prices or len(prices) > verification_patterns.MAX_TESTS
            or len(prices) != len(json.loads(raw, object_pairs_hook=_unique))
            or any(not suite_maintenance._file(name) or len(name.encode()) > _TEST_BYTES
                   or not record.finite_number(cost) for name, cost in prices.items())):
        return none
    delta = verification_delta.direct(scratch, base, tree, prices)
    if not delta or not all(map(suite_maintenance._file, delta["unpriced"])):
        return none
    if delta["removed"]:
        # Every alert file is priced, so a changed one absent from names was deleted.
        alerts = _alert_files(prices, commands, stack)
        deleted = set(alerts).intersection(delta["paths"]).difference(delta["names"])
        survivors = tuple(name for name in alerts if name not in deleted)
        if survivors and not verification_patterns._available(scratch, tree, survivors):
            return none
        sample = None
        if alerts and not deleted:
            sample = _sample(delta, None, prices, _split(scratch, base, commands), partial=alerts)
        if not sample:
            sample = _additions(delta, prices, commands, stack)
            if sample and not verification_patterns._available(scratch, tree, sample[0]):
                return none
        data = {"v": 1, "limited": "removed"}
    else:
        impact = verification_patterns.impact(
            scratch, base, tree, prices, delta["paths"], require_files=True, allow_change_limit=True)
        if not impact or impact.get("limited") not in (None, "change-bytes"):
            return none
        data = _prediction(delta, impact, prices)
        sample = _sample(delta, impact, prices, _split(scratch, base, commands), commands=commands, stack=stack)
        data["elapsed"] = time.monotonic() - started
    if sample is not None:
        names, panel = sample
        payload = json.dumps({**data, "sample": panel}, separators=(",", ":"), allow_nan=False)
        if len(payload) <= _PAYLOAD_BYTES:
            return (payload, names) if with_names else payload
    if not delta["removed"]:
        payload = json.dumps(data, separators=(",", ":"), allow_nan=False)
        if len(payload) <= _PAYLOAD_BYTES:
            return (payload, None) if with_names else payload
    return none


def _prediction(delta, impact, prices):
    limited = impact.get("limited")
    if limited:
        groups = {"direct": delta["names"]}
    else:
        groups = {"direct": delta["names"], "patterns": impact["patterns"]}
        for budget in (10, 30, 60):
            groups[f"related{budget}"] = _related(impact["related"], prices, budget)
    data = {"v": 1, "unpriced": _digests(delta["unpriced"])}
    if limited:
        data["limited"] = limited
    data.update((key, _digests(names)) for key, names in groups.items())
    data["seconds"] = {key: math.fsum(prices[name] for name in names) for key, names in groups.items()}
    return data


def _file_map(names):
    """Exact digest -> file digest for valid `names`, or None on invalid or ambiguous input."""
    from . import land
    mapped = {}
    for name in names:
        # A case suffix can hold the only trace of a decoding error.
        if "\ufffd" in name:
            return None
        file = land._file(name)
        if not suite_maintenance._file(file):
            return None
        try:
            key, target = _digests([name])[0], _digests([file])[0]
        except ValueError:
            return None
        if (file != name) != (key != target) or mapped.setdefault(key, target) != target:
            return None
    return mapped


def _record_comparison(db, forecast, alert, labels, flaky, where, args):
    """Which groups selected each alerted file, independent of what actually ran."""
    data = json.loads(forecast)
    if "seconds" not in data:
        return
    selected = {}
    for group in sorted((*data["seconds"], "unpriced")):
        for digest in data[group]:
            selected.setdefault(digest, []).append(group)

    def matches(names):
        if (mapped := _file_map(names)) is None:
            raise ValueError("invalid test file")
        return {key: selected.get(key, []) for key in sorted(set(mapped.values()))}

    payload = json.dumps({"v": 1, "alert": hashlib.sha256(alert.encode()).hexdigest(),
                          "forecast": hashlib.sha256(forecast.encode()).hexdigest(),
                          "labels": matches(labels), "flaky": matches(flaky)}, separators=(",", ":"))
    if len(payload) <= _PAYLOAD_BYTES:
        _attach(db, "verification_comparison", payload,
                where + " AND verification_forecast=? COLLATE BINARY AND verification_alert=? COLLATE BINARY",
                (*args, forecast, alert))


def _record_verification_alert(db, result, row, stack, head, started, finished, seal, after, through,
                               forecast, decision):
    """Only the runner's returned names and attempt counts, before any isolation."""
    from . import gate
    outcome = result.outcome
    if (type(outcome) is not str or outcome not in ("pass", "fail")
            or type(result.evidence) is not tuple or len(result.evidence) != 3
            or not batch_replay._in_order(0, started, finished) or after < 0):
        return
    if not all(type(items) is list and len(items) <= _ALERT_ITEMS for items in result.evidence):
        return
    parts, flaky, exits = result.evidence
    # A moved checkout clears exits. Only an empty plan can pass without running anything.
    if not exits and (result.marks or outcome != "pass"):
        return
    for codes in exits:
        if (type(codes) is not list or not 1 <= len(codes) <= _ATTEMPTS
                or any(type(code) is not int or not gate.ran_to_end(code) for code in codes)):
            return
    labels = []
    for part in parts:
        if (type(part) is not dict or type(tests := part.get("tests")) is not list
                or not tests or len(labels) + len(tests) > _ALERT_ITEMS):
            return
        labels.extend(tests)
    confirmed = _digests(labels)
    if outcome == "pass":
        labels, confirmed = [], []
    flaky = flaky.copy()
    base = {"v": 1, "labels": confirmed, "flaky": _digests(flaky), "attempts": list(map(len, exits))}
    payload = json.dumps(base, separators=(",", ":"))
    if len(payload) > _PAYLOAD_BYTES:
        return
    if outcome == "fail" and (mapped := _file_map(labels)):
        files = {key: target for key, target in sorted(mapped.items()) if key != target}
        if files and files.keys().isdisjoint(files.values()):
            projected = json.dumps({**base, "v": 2, "files": files}, separators=(",", ":"))
            if len(projected) <= _PAYLOAD_BYTES:
                payload = projected
    where = (_CHECK_ROW.format("", decision)
             + "AND finished_at=? AND outcome=? AND verification_shadow=? " + _BOUNDS)
    args = row, *stack, head, started, finished, outcome, seal, after, through
    alert = _attach(db, "verification_alert", payload, where, args)
    if alert and forecast and (labels or flaky):
        _optional(db, _record_comparison, forecast, alert, labels, flaky, where, args)


def _optional(db, writer, *args):
    # Make the required update durable before doing optional work under the same writer lock.
    db.commit()
    try:
        return writer(db, *args)
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None


def _start(line, run_id, tree, batch, decision, head=None, *, shadow=None, forecast=None,
           names=None, attempt=None):
    now = time.time()

    def write(db):
        db.execute(SCHEMA)
        members, size = batch
        stack = line, run_id, tree, json.dumps(members), size
        # A fresh rebase can give each poll of the same held tree a different commit.
        # Keep the first and last sightings, never guessing when the hold lifted.
        if decision == "hold" and db.execute(
                "UPDATE landing_decisions SET finished_at=? WHERE rowid=("
                "SELECT MAX(rowid) FROM landing_decisions WHERE line=? AND run_id=? "
                f"AND {REPLAY}) AND decision='hold' "
                "AND tree_sha=? AND members=? AND batch_size=?", (now, *stack)).rowcount:
            return
        after = None if decision == "hold" else _check_bound(db)
        row = db.execute(
            "INSERT INTO landing_decisions (line, run_id, tree_sha, members, batch_size, "
            "decision, head_sha, started_at, finished_at, after_check) "
            "SELECT ?1, run_id, ?3, ?4, ?5, ?6, ?7, ?8, "
            "CASE WHEN ?6='hold' THEN ?8 END, ?9 "
            "FROM runs WHERE run_id=?2", (*stack, decision, head, now, after))
        if not row.rowcount:
            return
        rowid = row.lastrowid
        seal = stored = sample = None
        if shadow is not None:
            seal = _optional(db, _record_verification_shadow, rowid, stack, head, now, shadow,
                             decision)
        if seal and decision == "check":
            where = _OPEN + "AND verification_shadow=?{0} AND after_check=?"
            args = rowid, *stack, head, now, seal, after
            if forecast:
                stored = _optional(db, _attach, "verification_forecast", forecast,
                                   where.format("", "check"), args)
            if stack[3:] == (json.dumps([run_id]), 1):
                _optional(db, _attach, "verification_focus_s",
                          lambda db: _focus(db, run_id, head, after, now),
                          where.format(" COLLATE BINARY", "check"), args, "REAL")

            def confirm(db):
                # Decoding can hide a trigger's UTF-16 rewrite.
                exact = (where + " AND verification_forecast=?{0}").format(" COLLATE BINARY", "check")
                if db.execute(f"SELECT 1 FROM landing_decisions {exact}", (*args, forecast)).fetchone():
                    return rowid, now, seal, hashlib.sha256(forecast.encode()).hexdigest(), names

            if stored and names and attempt is not None:
                sample = _optional(db, confirm)
        return (rowid, stack, now, seal, after, stored), sample

    if saved := history._write(write):
        inserted, sample = saved
        if attempt is not None:
            attempt.sample = sample
        if decision == "hold":
            row, stack, *_ = inserted
            # Even a full database on the extra write must leave the hold committed.
            with suppress(Exception):
                history._write(lambda db: _observe(db, row, stack, now))
        return inserted


def hold(line, run_id, tree, batch):
    _start(line, run_id, tree, batch, "hold")


@contextmanager
def check(directory, state, identity, decision, batch, *, collect=False, shadow=None, scratch=None):
    """Keep the start even if killed. An interrupted check has no returned outcome."""
    from . import gate
    line, tree, head = state["waiting_on"]["line"], identity["tree_sha"], identity["head_sha"]
    batch = batch or ([directory.name], 1)
    payload = forecast = names = None
    if type(decision) is str and decision in ("check", "behind") and shadow is not None:
        try:
            payload = _shadow_payload(line, tree, head, shadow)
            if payload and decision == "check" and scratch is not None:
                forecast, names = _forecast(scratch, shadow[0], tree, shadow[2], with_names=True,
                                            stack=(line, batch))
        except (gitcall.Stopped, record.StopRequested):
            raise
        except Exception:
            pass
    result = SimpleNamespace(identity=identity, outcome=None, marks=[], maintenance=None, evidence=None,
                             sample=None, row=None)
    started = _start(line, directory.name, tree, batch, decision, head,
                     shadow=payload, forecast=forecast, names=names, attempt=result)
    row, stack, started_at, seal, lower, forecast = started or (None,) * 6
    after = _checks_mark() if collect and decision == "check" and started else None
    normal = False
    try:
        yield result
        normal = True
    finally:
        if row:
            finished = time.time()
            all_zero = False
            # A stopped command leaves a None mark even if its deadline expired
            # before it started. An empty command list returns with no marks.
            if result.outcome != "short":
                marks = result.marks
                if normal and after is not None:
                    seen, all_zero = False, True
                    for mark in marks:
                        seen = True
                        if not gate.ran_to_end(mark):
                            result.outcome = None
                            all_zero = False
                            break
                        all_zero = all_zero and type(mark) is int and mark == 0
                    all_zero = all_zero and seen
                elif not all(map(gate.ran_to_end, marks)):
                    result.outcome = None

            def finish(db):
                upper = _check_bound(db)
                updated = db.execute(
                    "UPDATE landing_decisions SET finished_at=?, outcome=?, through_check=? WHERE rowid=?",
                    (finished, result.outcome, upper, row)).rowcount
                if updated == 1 and normal:
                    if seal:
                        _optional(db, _record_verification_alert, result, row, stack, head,
                                  started_at, finished, seal, lower, upper, forecast, decision)
                    if (seal and result.outcome == "pass") or (decision == "narrow" and result.outcome == "unanswered"):
                        _optional(db, lambda db: db.execute(_WINDOW_INDEX))
                return updated

            updated = history._write(finish)
            if updated == 1 and normal:
                result.row = row
            if updated == 1 and normal and after is not None:
                with suppress(Exception):
                    if (all_zero and result.outcome == "pass"
                            and not isinstance(marks, (str, bytes, bytearray, memoryview, Mapping, Set))):
                        report = getattr(result, "maintenance", None)
                        # Stored as given: only its reader, _parse_maintenance, decides it is usable.
                        if isinstance(report, dict):
                            payload = json.dumps(report, allow_nan=False)
                            through = _checks_mark()
                            if through is not None and after <= through:
                                history._write(lambda db: _record_maintenance(
                                    db, payload, row, stack, head, started_at, finished,
                                    after, through))
