"""Keep both answers to a queue-head poll for comparison with later worker launches.

The gate has already decided and unlocked. Only memory prices change in the replay.
"""

from contextlib import closing
import json
import sqlite3
import time

from . import history, memory_forecast, record, waiter


_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_comparisons (
    run_id TEXT, queue_since REAL, at REAL, incoming_boot TEXT,
    slot_started_at REAL, slot_boot TEXT,
    admitted INTEGER, trial_admitted INTEGER,
    free_mb REAL, min_free_mb REAL,
    peak_mb REAL, starting_mb REAL, starting_count INTEGER,
    trial_peak_mb REAL, trial_starting_mb REAL, trial_starting_count INTEGER,
    startup_mb REAL, starters TEXT
)
"""


def _keep(row):
    path = history.path()
    since = time.time() - history.READINGS_KEPT_FOR
    marks = ",".join("?" * len(row))
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        # As in waiter.connect, never checkpoint under the writer lock.
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        with waiter.writing(path, wait=False), db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
            db.execute("CREATE INDEX IF NOT EXISTS memory_comparisons_at ON memory_comparisons(at)")
            db.execute(f"INSERT INTO memory_comparisons VALUES ({marks})", row)
            db.execute("DELETE FROM memory_comparisons WHERE at < ?", (since,))


def observe(decision):
    peak, starting, details = memory_forecast.project(
        decision.prices, decision.state, decision.peak, decision.starters)
    holders = memory_forecast.distinct_starters(decision.starters)
    starters = [dict(run_id=record.text(holder.state, "run_id"), role=record.text(holder.state, "step"),
                     remaining_mb=holder.remaining_mb, measured_mb=holder.measured_mb, projection=projection)
                for holder, projection in zip(holders, details["starters"], strict=True)]
    _keep((decision.run_id or None, decision.queue_since, decision.at, record.process_boot(decision.state),
           decision.slot_started_at, decision.slot_boot, decision.admitted, decision.admits(peak, starting),
           decision.free_mb, decision.min_free_mb, decision.peak, *decision.starting, peak, *starting,
           details["startup_mb"], json.dumps(starters, separators=(",", ":"), allow_nan=False)))
