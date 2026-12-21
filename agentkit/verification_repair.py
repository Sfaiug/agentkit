"""Recorded nonflaky alert digests from a run's latest failed landing batch.

Observations only — never blame for `run_id` or test results for its repaired revision.
"""

from contextlib import closing
import hashlib
import json
import sqlite3

from . import batch_replay, gitcall, history, landing_history, record, verification_result

_ENC = {b"a": "utf-8", b"a\0": "utf-16-le", b"\0a": "utf-16-be"}
_RECENT = ("FROM landing_decisions INDEXED BY ak_landing_batch_replay "
           f"WHERE line=? COLLATE BINARY AND {landing_history.REPLAY} ORDER BY rowid DESC LIMIT ?")
_COLS = ", ".join((
    *(f"CASE WHEN decision='check' COLLATE BINARY AND typeof({c})='text' THEN CAST({c} AS BLOB) END"
      for c in ("members", "tree_sha", "head_sha", "outcome", "verification_shadow", "verification_alert")),
    "CASE typeof(batch_size) WHEN 'integer' THEN batch_size END",
    *(f"CASE WHEN typeof({c}) IN ('integer','real') THEN {c} END" for c in ("started_at", "finished_at"))))
_QUERY = ("SELECT CASE WHEN decision='hold' COLLATE BINARY THEN 0 WHEN decision='check' "
          f"COLLATE BINARY THEN 1 END, CAST('a' AS BLOB), {_COLS} {_RECENT}")


def labels(line, run_id, command, now):
    """Sorted nonflaky label digests from `run_id`'s latest failed batch on `line`, or ()."""
    try:
        if not (all(type(t) is str and t.strip() and "\0" not in t and t.encode()
                    for t in (line, run_id, command))
                and run_id not in (".", "..") and "/" not in run_id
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
                        or any(op[1] in ("Column", "SorterOpen") for op in cursor.execute(
                            "EXPLAIN SELECT rowid " + _RECENT, (line, batch_replay.LIMIT)))):
                    return ()
                for is_check, probe, members, *raws, size, started, finished in cursor.execute(
                        _QUERY, (line, batch_replay.LIMIT)):
                    if is_check == 0:
                        continue
                    if (is_check != 1 or not (encoding := _ENC.get(probe))
                            or (batch := batch_replay._batch(
                                landing_history._text(members, encoding), size)) is None):
                        return ()
                    if run_id in batch:
                        tree, head, outcome, seal, alert = (landing_history._text(r, encoding) for r in raws)
                        if (outcome == "fail" and all(map(verification_result._moment, (started, finished)))
                                and batch_replay._in_order(now - batch_replay.WINDOW, started, finished, now)
                                and landing_history.shadow_digest(seal, line, tree, head) == want
                                and (evidence := verification_result._alert(alert, outcome)) is not None):
                            flaky = set(evidence["flaky"])
                            return tuple(h for h in evidence["labels"] if h not in flaky)
                        return ()
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return ()
    return ()
