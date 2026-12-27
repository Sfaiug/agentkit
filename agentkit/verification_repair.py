"""Recorded nonflaky alert digests from the latest failed landing batch some runs shared.

Observations only — never blame for a run or test results for its repaired revision.
"""

from contextlib import closing
import hashlib
import json
import sqlite3

from . import batch_replay, gitcall, history, landing_history, record, verification_result

_ENC = {b"a": "utf-8", b"a\0": "utf-16-le", b"\0a": "utf-16-be"}
_TXT = "CASE typeof({0}) WHEN 'text' THEN CAST({0} AS BLOB) END"
_WHERE = ("FROM landing_decisions INDEXED BY ak_landing_batch_replay "
          f"WHERE line=? COLLATE BINARY AND {landing_history.REPLAY}")
_HEAD = ("SELECT CASE WHEN decision='hold' COLLATE BINARY THEN 0 WHEN decision='check' COLLATE BINARY THEN 1 END, "
         "CAST('a' AS BLOB), CASE WHEN decision='check' COLLATE BINARY AND typeof(members)='text' THEN "
         "CAST(members AS BLOB) END, CASE typeof(batch_size) WHEN 'integer' THEN batch_size END FROM landing_decisions WHERE rowid=?")
_BODY = ("SELECT " + ", ".join((*(map(_TXT.format, ("tree_sha", "head_sha", "outcome", "verification_shadow", "verification_alert"))),
                                *(f"CASE WHEN typeof({c}) IN ('integer','real') THEN {c} END" for c in ("started_at", "finished_at"))))
         + " FROM landing_decisions WHERE rowid=?")


def labels(line, run_id, command, now):
    """Sorted nonflaky label digests from `run_id`'s latest failed batch on `line`, or ()."""
    return overlap(line, (run_id,), command, now)


def overlap(line, runs, command, now, *, files=False):
    """`labels` of the latest batch on `line` that decided any of `runs`, or () unless it failed.
    With `files`, project each nonflaky case label to its recorded file digest, counting each once."""
    try:
        if not (all(type(t) is str and t.strip() and "\0" not in t and t.encode()
                    for t in (line, command, *runs))
                and all(run not in (".", "..") and "/" not in run for run in runs)
                and verification_result._moment(now)
                and batch_replay._in_order(now - batch_replay.WINDOW, now)):
            return ()
        want = hashlib.sha256(json.dumps([command], separators=(",", ":")).encode()).hexdigest()
        with closing(history._connect(readonly=True)) as db:
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * verification_result.TEXT)
            # Return true in C. SQLite swallows even KeyboardInterrupt in a Python callback.
            db.set_progress_handler(True.__bool__, 50_000)
            db.execute("PRAGMA busy_timeout=0")
            db.execute("BEGIN")
            with closing(db.cursor()) as cursor:
                cursor.row_factory = None
                if (cursor.execute("SELECT count(*), sum(name IS 'line') FROM "
                                   "pragma_index_info('ak_landing_batch_replay')").fetchone() != (1, 1)
                        or any(op[1] == "Column" for op in cursor.execute(
                            "EXPLAIN SELECT rowid " + _WHERE, (line,)))):
                    return ()
                for rowid, in cursor.execute(f"SELECT rowid {_WHERE} ORDER BY rowid DESC LIMIT ?",
                                             (line, batch_replay.LIMIT)).fetchall():
                    is_check, probe, members, size = cursor.execute(_HEAD, (rowid,)).fetchone()
                    if is_check == 0:
                        continue
                    if (is_check != 1 or not (encoding := _ENC.get(probe))
                            or (batch := batch_replay._batch(landing_history._text(members, encoding), size)) is None):
                        return ()
                    if not set(runs).isdisjoint(batch):
                        *raws, started, finished = cursor.execute(_BODY, (rowid,)).fetchone()
                        tree, head, outcome, seal, alert = (landing_history._text(r, encoding) for r in raws)
                        if (outcome == "fail" and all(map(verification_result._moment, (started, finished)))
                                and batch_replay._in_order(now - batch_replay.WINDOW, started, finished, now)
                                and landing_history.shadow_digest(seal, line, tree, head) == want
                                and (evidence := verification_result._alert(alert, outcome, with_files=files)) is not None):
                            flaky = set(evidence["flaky"])
                            kept = (h for h in evidence["labels"] if h not in flaky)
                            if files:
                                projected = evidence["files"]
                                return tuple(sorted({projected.get(h, h) for h in kept}))
                            return tuple(kept)
                        return ()
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return ()
    return ()
