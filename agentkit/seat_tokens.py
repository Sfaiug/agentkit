"""Seat usage and transcript cursors, committed together so a retry counts nothing twice."""

from contextlib import closing
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from . import config, harness, history

# Each table's columns, in order: a table made before a column was added gets it at its end.
# A usage row's account is the login of the seat that owned its conversation when the tick read
# it; its model and counts by type are NULL where its harness does not tell them; its orchestrator
# and effort are `orchestrating`'s; its seat is the `history.seat_key` of the one owning its
# source as it was first filed, NULL where none did.  Its role is NULL for the seat's own, and
# `reviewer` for a turn of the seat's final check (`checked`).  A turn row
# is a seat's turn as its harness timed it, at the moment it ended, its event, repo, account,
# orchestrator and effort as a usage row read from that file in that tick holds them.  A turn's
# model row is the harness and model id its orchestrator's own entry named as it was first filed
# (`config.current_model`), none for a turn with no orchestrator.  It is a table of its own, not
# columns of `seat_turns`: every collector so far files a turn by position, seven values, and ak
# puts the previous release back when health breaks, so a wider `seat_turns` would fail that
# collector's insert and roll back its whole tick; a turn it files simply has no model row.
TABLES = {
    "seat_sources": ("path TEXT PRIMARY KEY", "harness TEXT", "repo TEXT", "cursor TEXT",
                     "account TEXT"),
    "seat_usage": ("event TEXT PRIMARY KEY", "repo TEXT", "at REAL", "tokens INTEGER",
                   "account TEXT", "model TEXT", "input INTEGER", "cache_write INTEGER",
                   "cache_read INTEGER", "output INTEGER", "orchestrator TEXT", "effort TEXT",
                   "seat REAL", "role TEXT"),
    "seat_turns": ("event TEXT PRIMARY KEY", "repo TEXT", "at REAL", "seconds REAL",
                   "account TEXT", "orchestrator TEXT", "effort TEXT"),
    "seat_turn_models": ("event TEXT PRIMARY KEY", "harness TEXT", "model TEXT"),
}


def orchestrating(cfg, seat):
    """The model and effort seat record `seat` orchestrates with, as a run it launched now would
    keep them as its `orchestrator` and `orchestrator_effort`: neither where that run would keep
    no effort, as for a model `cfg` does not hold.  Read from the record as the tick reading a
    line found it, so nothing stored needs repair when the seat, its models or its conversations
    change: a line the seat wrote before a move, of a source that tick found the seat still
    owning (`seat_token_sources`), is filed under what it found the seat moved to.  The owner,
    21 Nov 2026, left it so ("Drop it"): two designs keeping what the seat left failed seven
    reviews on a record edited beside a tick, for a seat's lines of the stretch between two
    ticks, each move."""
    model = seat.get("orchestrator")
    try:
        effort = config.launched_effort(config.run_efforts(cfg, seat), model, "orchestrator")
    except TypeError:       # efforts ak did not write: a number, or a word where it writes a table
        effort = None
    return (None, None) if effort is None else (model, effort)


def made(db):
    """Each of `TABLES` in `db`, with every column it names."""
    for table, columns in TABLES.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({', '.join(columns)})")
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column.split()[0] not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
    db.execute("CREATE INDEX IF NOT EXISTS seat_usage_at ON seat_usage(at)")


def checked(cfg, record, name, out):
    """File each model of a final check's turn once, even if another cannot be kept."""
    def keep(db):
        made(db)
        for row in rows:
            try:
                db.execute("INSERT INTO seat_usage (event, repo, at, tokens, account, model, input, "
                           "cache_write, cache_read, output, orchestrator, effort, seat, role) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reviewer') "
                           "ON CONFLICT(event) DO NOTHING", row)
            except (sqlite3.Error, OverflowError, ValueError) as exc:
                history.warn(exc)

    try:
        out, record = Path(out), record if isinstance(record, dict) else {}
        adapter = config.model(cfg, name)["harness"]
        at = history.turn_end(out)
        account = (out / "account").read_text() if (out / "account").is_file() else None
        repo = Path(raw).name if (raw := _utf8(record.get("repo"))) else ""
        # a model whose name SQLite cannot hold keeps its counts, as one its harness does not name
        rows = [(f"{adapter}:{out.resolve()}:{model}".encode("utf-8", "backslashreplace").decode(), repo, at,
                 sum(counts), _utf8(account) or config.DEFAULT_ACCOUNT, _utf8(model), *counts,
                 *orchestrating(cfg, record), history.seat_key(record))
                for model, counts in harness.load(adapter).turn_usage(out)[2].items()]
        history._write(keep)
    except Exception:       # whatever its reader or SQLite raises, the check goes on
        pass


def _utf8(value):
    """`value` where SQLite can bind it as UTF-8 text, else None."""
    if not isinstance(value, str):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


def _filed(db, adapter, usage=2**63 - 1, turns=2**63 - 1):
    """The event keys up to each table's last row when the stores were filed. Later
    appends are harmless, but a surviving cursor cannot vouch for a rebuilt table."""
    digest = hashlib.sha256()
    through = []
    for table, last in (("seat_usage", usage), ("seat_turns", turns)):
        digest.update(table.encode())
        high = 0
        # Both event and rowid are in the primary key index.
        for row, event in db.execute(f"SELECT rowid, hex(event) FROM {table} WHERE event >= ? "
                                     "AND event < ? AND rowid <= ? ORDER BY event",
                                     (adapter + ":", adapter + ";", last)):
            high = max(high, row)
            digest.update(event.encode())
            digest.update(b"\n")
        through.append(high)
    return [*through, digest.hexdigest()]


def _backed(hint, stamp, adapter, filed):
    return (isinstance(hint, list) and len(hint) == 4 and hint[0] == stamp
            and all(type(row) is int and 0 <= row < 2**63 for row in hint[1:3])
            and hint[1:] == filed(adapter, *hint[1:3]))


def _cursor(saved):
    try:
        cursor = json.loads(saved)
        if isinstance(cursor, dict):
            return cursor
    except (TypeError, ValueError, RecursionError):
        pass
    return {}


def read(since, until):
    from . import orch

    seats = config.session_records()
    if not seats:
        try:
            with closing(history._connect(readonly=True)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'seat_sources'").fetchone():
                    return [], []
        except (OSError, sqlite3.Error):
            return [], []

    registrations, missing, owners, marks = [], [], {}, {}

    def register(paths, adapter, seat_name, repo, login, mark, owned):
        adapter = _utf8(adapter)
        login = _utf8(login) or config.DEFAULT_ACCOUNT
        for path in paths:
            try:
                if not owned and not Path(path).is_file():
                    continue
                path = _utf8(str(Path(path).resolve()))
            except (OSError, RuntimeError, ValueError):
                path = None
            if not path or not adapter:
                if owned:
                    missing.append(f"{seat_name} ({adapter or 'unknown harness'})")
                continue
            owners[path] = seat_name
            if mark is not None:
                marks[path] = mark
            registrations.append((path, adapter, repo, login))

    unreadable = ([], ["seat usage unreadable"])
    # Finish even lazy directory walks before taking the writer. Another tick may
    # advance a cursor in the meantime, so read it only after registration below.
    try:
        cfg = orch.loaded()
        for name, seat in seats.items():
            plugin = orch.seat_plugin(seat, cfg=cfg)
            repo = Path(raw).name if (raw := _utf8(seat.get("repo"))) else ""
            mark = orchestrating(cfg, seat)
            mark += config.current_model(mark[0])
            # A clear or harness switch before a tick leaves the prior conversation in `left`
            # before `seat_sources` has seen it; read each under its own harness and login, and
            # under the seat's orchestrator only where its harness has not changed.
            then = {key: value for key, value in seat.items()
                    if key not in harness.LAUNCH_KEYS and key != "left"}
            for was in seat.get("left") if isinstance(seat.get("left"), list) else ():
                if (not isinstance(was, dict)
                        or not (adapter := _utf8(was.get("harness")))
                        or not (prior := _utf8(was.get("conversation")))
                        or (was.get("account") is not None and _utf8(was["account"]) is None)):
                    continue
                was_record = {**then, **was}
                try:
                    left_sources = harness.load(adapter).seat_token_sources(was_record, prior)
                except (OSError, RuntimeError, ValueError):
                    continue
                if left_sources:
                    register(left_sources, adapter, name, repo, was_record.get("account"),
                             mark if adapter == plugin.name else None, owned=False)
            try:
                sources = plugin.seat_token_sources(seat)
            except (OSError, RuntimeError, ValueError):
                sources = None
            if sources is None or (not sources and seat.get("conversation")):
                missing.append(f"{name} ({plugin.name or 'unknown harness'})")
                continue
            register(sources, plugin.name, name, repo, seat.get("account"), mark, owned=True)
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        history.warn(exc)
        return unreadable

    def collect(db):
        def save(source, cursor):
            db.execute("UPDATE seat_sources SET cursor = ? WHERE path = ?",
                       (json.dumps(cursor), source))

        @cache
        def filed(adapter, *through):
            return _filed(db, adapter, *through)

        made(db)
        db.executemany("INSERT INTO seat_sources VALUES (?, ?, ?, '{}', ?) ON CONFLICT(path) "
                       "DO UPDATE SET repo = excluded.repo, account = excluded.account",
                       registrations)
        pending, updated = [], set()
        # Keep reading known conversations after a clear, rename, harness change or seat removal.
        for source, adapter, repo, saved, account in db.execute(
                "SELECT * FROM seat_sources").fetchall():
            cursor = _cursor(saved)
            plugin = harness.load(adapter)
            stamp = plugin.seat_token_stamp(source)
            hint = cursor.pop("whole", None)
            if (stamp and source not in owners and cursor.get("source") == source
                    and _backed(hint, stamp, adapter, filed)):
                pending.append((source, adapter, cursor, stamp, hint))
                continue
            cursor["source"] = source
            orchestrator, effort, *release = marks.get(source, (None,) * 4)
            owner = history.seat_key(seats.get(owners.get(source)))
            try:
                whole = plugin.seat_token_entries(source)
                entries = (lines(source, cursor) if whole is None
                           else ((f"{source}:{n}", entry) for n, entry in enumerate(whole)))
                for place, entry in entries:
                    # An entry SQLite cannot hold, a lone surrogate or a number past its
                    # integers or a float, raises before it writes; the entries after it go on.
                    try:
                        at, key, seconds = plugin.seat_turn(entry) or (None,) * 3
                        if (at := harness.moment(at)) is not None:
                            # As first filed: a file read again from its start changes no turn.
                            event = f"{adapter}:{key or place}"
                            if (db.execute("INSERT OR IGNORE INTO seat_turns VALUES "
                                           "(?, ?, ?, ?, ?, ?, ?)",
                                           (event, repo, float(at), seconds, account,
                                            orchestrator, effort)).rowcount
                                    and orchestrator is not None):
                                db.execute("INSERT OR IGNORE INTO seat_turn_models VALUES "
                                           "(?, ?, ?)", (event, *release))
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                        stamp = None
                    kept = dict(cursor)
                    try:
                        usage = plugin.seat_token_usage(entry, cursor)
                        if usage is None:
                            continue
                        at, key, tokens, model, counts = usage
                        if ((at := harness.moment(at)) is not None
                                and isinstance(tokens, int) and tokens >= 0):
                            counts = counts or [None] * 4
                            # A repeat counting more replaces all its line set but the seat
                            # it was first filed under, so the counts, model, login and
                            # orchestrating stay those of the line that set the tokens.  A
                            # source read whole keeps its entries as first filed, as a turn does.
                            # Columns are named so an older history.db still carrying `listed_usd`
                            # takes new rows without writing it.
                            db.execute("INSERT INTO seat_usage "
                                       "(event, repo, at, tokens, account, model, input, "
                                       "cache_write, cache_read, output, orchestrator, effort, seat) "
                                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                                       "ON CONFLICT(event) DO UPDATE SET "
                                       "tokens = excluded.tokens, account = excluded.account, "
                                       "model = excluded.model, input = excluded.input, "
                                       "cache_write = excluded.cache_write, "
                                       "cache_read = excluded.cache_read, "
                                       "output = excluded.output, "
                                       "orchestrator = excluded.orchestrator, "
                                       "effort = excluded.effort "
                                       "WHERE excluded.tokens > tokens AND ?",
                                       (f"{adapter}:{key or place}", repo, at, tokens, account,
                                        model, *counts, orchestrator, effort, owner, whole is None))
                            continue
                    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                        stamp = None
                    # A line filing no row moves the cursor by nothing: a running count then
                    # grows from the last line filed.
                    cursor.clear()
                    cursor.update(kept)
                if whole is not None and stamp and stamp == plugin.seat_token_stamp(source):
                    updated.add(adapter)
                    pending.append((source, adapter, cursor, stamp, None))
                    continue
            except OSError:
                if source in owners:
                    missing.append(f"{owners[source]} ({adapter})")
                if hint is None:
                    continue
            save(source, cursor)

        # Give all quiet stores of one reader the same bounds, so the next tick
        # checks its event indexes just once even when the stores changed apart.
        for source, adapter, cursor, stamp, hint in pending:
            if adapter not in updated:
                continue
            cursor["whole"] = [stamp, *filed(adapter)]
            if hint != cursor["whole"]:
                save(source, cursor)
        rows = db.execute("SELECT repo, at, tokens FROM seat_usage WHERE at >= ? AND at <= ?",
                          (since, until)).fetchall()
        return rows, sorted(set(missing))

    return history._write(collect) or unreadable


def lines(source, cursor):
    """(where it starts, its entry) of each whole line of that log past the cursor, the cursor
    moved past them all once all are given: the log read from its start where another file is at
    its path or it shrank."""
    with Path(source).open("rb") as stream:
        stat = os.fstat(stream.fileno())
        identity = [stat.st_dev, stat.st_ino]
        offset = cursor.get("offset", 0)
        if cursor.get("identity") != identity or offset > stat.st_size:
            offset = 0
        stream.seek(offset)
        while stream.tell() < stat.st_size:
            line = stream.readline(stat.st_size - stream.tell())
            if not line.endswith(b"\n"):
                break       # the harness may still be writing this line
            start, offset = offset, stream.tell()
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            yield f"{source}:{start}", entry
        cursor.update(identity=identity, offset=offset)
