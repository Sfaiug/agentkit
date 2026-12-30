"""A launch's peak can't say how much the worker still held at a queue decision.
Keep the same startup readings on the decision's monotonic clock, keyed by boot
and exact launch so even a retry at the same filesystem timestamp stays separate.
"""

import sqlite3


_SCHEMA = """
CREATE TABLE IF NOT EXISTS launch_samples (
    run_id TEXT, boot TEXT, launched_ns INTEGER, observed_ns INTEGER,
    sampled_ns INTEGER, mb REAL,
    PRIMARY KEY (launched_ns, run_id, boot, observed_ns, sampled_ns)
) WITHOUT ROWID
"""


def keep(db, launch, sampled_ns, mb, cutoff):
    owner = launch.identity
    db.execute(_SCHEMA)
    # Conflicting readings at an indistinguishable instant have no reliable order.
    db.execute("INSERT INTO launch_samples VALUES (?, ?, ?, ?, ?, ?) "
               "ON CONFLICT(launched_ns, run_id, boot, observed_ns, sampled_ns) "
               "DO UPDATE SET mb=NULL WHERE mb != excluded.mb",
               (owner.run_dir.name, owner.boot, launch.stamp[1], launch.observed_ns, sampled_ns, mb))
    db.execute("DELETE FROM launch_samples WHERE launched_ns < ?", cutoff)


def completed(db, by_key):
    """Ordered (sampled_ns, MiB) pairs by exact key from launch_memory.completed in this snapshot."""
    samples = {}
    keys = list(by_key)
    try:
        # Drive indexed seeks from the requested keys, staying below SQLite's 999 parameter limit.
        for start in range(0, len(keys), 200):
            batch = keys[start:start + 200]
            marks = ", ".join(f"({i}, ?, ?, ?, ?)" for i in range(len(batch)))
            rows = db.execute(
                f"WITH wanted(i, run_id, boot, launched_ns, observed_ns) AS (VALUES {marks}) "
                "SELECT i, sampled_ns, CASE WHEN typeof(mb) IN ('integer','real') THEN mb END "
                "FROM wanted CROSS JOIN launch_samples USING (launched_ns, run_id, boot, observed_ns) "
                "WHERE typeof(sampled_ns)='integer' AND sampled_ns >= observed_ns "
                "ORDER BY i, sampled_ns",
                [value for key in batch for value in key])
            for i, sampled_ns, mb in rows:
                key = batch[i]
                # Keep conflicting/invalid readings as None so evaluation sees the gap in order.
                valid = mb is not None and 0 < mb <= by_key[key]["peak_mb"]
                samples.setdefault(key, []).append((sampled_ns, mb if valid else None))
    except sqlite3.Error:    # Older stores have only the highs.
        return {}
    return samples
