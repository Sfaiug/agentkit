"""Best-effort SQLite history for completed and running agentkit runs."""

import contextlib
import errno
import functools
import hashlib
import json
import math
import os
import re
import socket
import sqlite3
import threading
import time
from pathlib import Path
from statistics import median

from . import closed_stream, config, gitcall, hand_in, host, launch_memory, record, run_storage, waiter

_LOCK = threading.Lock()
SUMMARY_TASKS = 20    # the status line looks back over this many finished runs per repo
SUMMARY_WORDS = 400   # ... and contrasts tasks over this many words outside the checks block
SUMMARY_POINTS = 3    # ... and tasks over this many numbered goal points, by median rounds
# The repository the smoke and e2e suites clone: its runs are tests, never work to learn from.
# A row holds its checkout's folder name, and every suite's checkout was named this, even the
# e2e gate's of the remote it had of its own.
SANDBOX_REPO = "agentkit-smoke"
# How a row ends whose run or record went before the row heard its ending
# (`transitions.history_agree`): neither a pass nor a fail, so no statistic reads it.
UNKNOWN = "unknown"
# The condition every statistic reads rows under: no stopped run, none of unknown ending and no
# suite's (`suite_run`).  Other values stay as written, except duplicated thread tokens repaired
# by `_recount_tokens`.
REAL_WORK = (f"COALESCE(final_state,'') NOT IN ('stopped', '{UNKNOWN}') "
             "AND NOT suite_run(run_id, repo)")
STEP_COLUMNS = {"executor": "executor_seconds", "done-when": "done_when_seconds",
                "reviewer": "reviewer_seconds", "merge": "merge_seconds"}
# The waits a run marks, each summed across its resumes; NULL on a row written before them.
# A landing check's wait for a heavy-suite turn is the lander's, inside the run's line wait.
# Each counted in its `<wait>_wait_seconds` column (`waiter.add_wait`).
WAITS = ("slot", "suite", "merge", "lander")
SLOT_GATES = {"count": "admission", "load": "admission", "cpu": "admission", "disk": "admission",
              "memory": "memory", "unit memory": "memory"}
_OPEN = {}     # run_id -> [step, since, opened]: the step this process runs, counted up to
               # `since`, which moves only in a writer's turn, and its phase row's start

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    repo TEXT,
    executor TEXT,
    reviewer TEXT,
    rounds_used INTEGER,
    final_state TEXT,
    verdict TEXT,
    started_at REAL,
    finished_at REAL,
    executor_seconds REAL,
    done_when_seconds REAL,
    reviewer_seconds REAL,
    merge_seconds REAL,
    total_seconds REAL,
    executor_tokens INTEGER,
    reviewer_tokens INTEGER,
    peak_rss_mb REAL,
    session TEXT,
    task_words INTEGER,
    task_points INTEGER,
    task_checks INTEGER,
    task_files TEXT,
    orchestrator TEXT,
    changed_lines INTEGER,
    slot_wait_seconds REAL,
    suite_wait_seconds REAL,
    merge_wait_seconds REAL,
    lander_wait_seconds REAL
)
"""

MIGRATIONS = (("repo", "TEXT"), ("finished_at", "REAL"), ("peak_rss_mb", "REAL"),
              ("task_words", "INTEGER"), ("task_points", "INTEGER"),
              ("task_checks", "INTEGER"), ("task_files", "TEXT"), ("orchestrator", "TEXT"),
              ("changed_lines", "INTEGER"), ("live_at", "REAL"), ("slot_wait_seconds", "REAL"),
              ("suite_wait_seconds", "REAL"), ("merge_wait_seconds", "REAL"),
              ("lander_wait_seconds", "REAL"), ("rules_bytes", "INTEGER"), ("change", "TEXT"),
              ("merge_sha", "TEXT"), ("parked_at", "REAL"), ("first_review_lines", "INTEGER"),
              ("landing_breaks", "INTEGER"), ("broke_after_merge", "TEXT"),
              ("own_orchestrator", "TEXT"), ("executor_effort", "TEXT"),
              ("own_orchestrator_effort", "TEXT"), ("kind", "TEXT"), ("counted_turns", "TEXT"),
              ("review_pair", "TEXT"), ("landing_flakes", "INTEGER"), ("plan_line", "TEXT"),
              ("no_review", "INTEGER"), ("check_rewritten_at", "REAL"),
              ("orchestrator_effort", "TEXT"), ("policy", "TEXT"),
              ("orchestrator_harness", "TEXT"), ("orchestrator_model", "TEXT"),
              ("executor_harness", "TEXT"), ("executor_model", "TEXT"),
              ("reviewer_effort", "TEXT"), ("reviewer_harness", "TEXT"),
              ("reviewer_model", "TEXT"), ("first_approved_at", "REAL"),
              ("first_approved_head", "TEXT"), ("has_shards", "INTEGER DEFAULT 0"),
              ("merge_observed_at", "REAL"), ("executor_start_mb", "REAL"),
              ("reviewer_start_mb", "REAL"), ("start_boot", "TEXT"),
              ("rolled_back_at", "REAL"), ("restored_sha", "TEXT"),
              ("suite_repository_id", "TEXT"))
# Columns of runs kept only to measure, left out of a run's status: its delivery, the most
# its unit held while each kind of worker was starting (`_start_reading`) on boot `start_boot`,
# its merge's first automatic rollback (`rolled_back`) and its suite timing key.
MEASURES = ("first_approved_at", "first_approved_head", "merge_observed_at",
            "executor_start_mb", "reviewer_start_mb", "start_boot",
            "rolled_back_at", "restored_sha", "suite_repository_id")
REWRITE_WINDOW = 14 * 86400     # how long after going live `ak plan check` counts as a rewrite
# Columns of runs an older agentkit made for a suite's measures and nothing wrote, dropped where a
# history still holds them: each check is a `checks` row now.  `suite_wait_seconds` stays, the
# heavy-suite turn waits `WAITS` counts, which the board's compute row reads.
# `merged` was also made outside the schema and never written; `merged()` reads changed_lines.
DROPPED = ("suite_cpu_seconds", "suite_wall_seconds", "suite_peak_mb", "suite_repo", "merged")

# One row per phase of a run, in order: each step a process ran (`STEP_COLUMNS`) and each wait
# it counted (`WAITS`, named `<wait> wait`), its end moved by each checkpoint or poll and
# by its close, so a row never lacks an end and a loop that died counts what its column counts.
# A run with no row keeps no phases.
PHASES_SCHEMA = """
CREATE TABLE IF NOT EXISTS phases (
    run_id TEXT,
    phase TEXT,
    started_at REAL,
    ended_at REAL,
    PRIMARY KEY (run_id, phase, started_at)
)
"""
PHASE_MIGRATIONS = (("wait_kind", "TEXT"),)

# One row per check a round or the lander runs, and per new answer of a merged run's live probe,
# written where it runs (`check`): `kind` is a round's `done-when`, `chosen`, `rules`, `base-proof` or `replay`, a
# delivery's `chosen-moved` (on the commit to merge, the chosen tests its target changed or all of a
# selection that failed), the lander's `landing` or `tip` (`round` NULL), or the live probe's `health`;
# `command` the text ak ran (a list a helper ran as one shell, a command a line; a suite's piece its `AK_SHARD=` share
# before it), `tree` the commit checked (the base's for a base proof, the target's tip for `tip`,
# merge for `health`; NULL for a scratch run's one workspace), `place` the host or helper, `exit`
# NULL where it never returned.  Its wait and wall are differences of its moments, and `rerun` is
# 1 where the command, or a list holding it, already ran on this tree in this run.  Since
# `CHECK_MIGRATIONS`, a command reaped here keeps what it used (`box.reaped`): `cpu_seconds` and
# `peak_mb`, plus `box_cpu_seconds` for a supervised box's reaped processes, NULL for one run
# elsewhere, run in ak's own process, or never reaped, and `narrow`, 1 for a narrowed re-run that
# hands back to the whole set if it passes. A helper's first passing piece keeps its
# prepare_seconds, separate from both the queue wait and execution. Pieces share a repository_id
# across worktrees and a split_id only within one invocation. A helper's CPU seconds and peak MiB
# cover the piece's whole cgroup, checkout included, and arrive only when its tree is removed.
# `early_failures` keeps a speculative named tip repeat's unique sorted test digests as JSON, or
# NULL for any other check or unclear outcome. `timings_complete` says of a passing landing of a
# suite that can run in pieces, run whole, whether its times are one for each test it ran
# (`suite_times.timings_complete`), NULL where it printed none and for any other check.
CHECKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    run_id TEXT,
    round INTEGER,
    kind TEXT,
    command TEXT,
    tree TEXT,
    place TEXT,
    exit INTEGER,
    requested_at REAL,
    started_at REAL,
    finished_at REAL,
    rerun INTEGER
)
"""
CHECK_MIGRATIONS = (("cpu_seconds", "REAL"), ("peak_mb", "REAL"), ("narrow", "INTEGER"),
                    ("prepare_seconds", "REAL"), ("repository_id", "TEXT"), ("split_id", "TEXT"),
                    ("box_cpu_seconds", "REAL"), ("helper_cpu_seconds", "REAL"),
                    ("helper_peak_mb", "INTEGER"), ("selected_times", "BLOB"),
                    ("early_failures", "TEXT"), ("timings_complete", "INTEGER"))
_SHARD_TIMES = "command GLOB 'AK_SHARD=*' AND finished_at>=started_at"

# One row per test a suite named as confirmed red or flaky, once its retries end.
TEST_REDS_SCHEMA = """
CREATE TABLE IF NOT EXISTS test_reds (
    run_id TEXT,
    round INTEGER,
    kind TEXT,
    tree TEXT,
    test TEXT,
    flaky INTEGER,
    at REAL
)
"""

CONFLICTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS conflicts (
    run_id TEXT,
    at REAL,
    how TEXT,
    target TEXT,
    tip TEXT,
    path TEXT,
    added_only INTEGER,
    outcome TEXT
)
"""

REVIEWS_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    run_id TEXT,
    review_id TEXT,
    harness TEXT,
    model TEXT,
    blocking INTEGER,
    followup INTEGER,
    note INTEGER,
    PRIMARY KEY (run_id, review_id)
)
"""
# One finished review per row: the identity that ran it, its weighed counts, and since these
# columns its round, the round's verdict and the effort it ran at (`record_review`); since
# these, the commit it reviewed and when ak first stood behind its PASS (`roundloop._review`),
# NULL where unknown or never approved.
REVIEW_MIGRATIONS = (("round", "INTEGER"), ("verdict", "TEXT"), ("effort", "TEXT"),
                     ("approved_at", "REAL"), ("reviewed_head_sha", "TEXT"))
# One row per record of a weighed review (`prompts.weigh_review`: the reviewer's and ak's
# replays) and per dispute its round answered, written with its `reviews` row: `handed` the
# kind handed in, `kind` as weighed, `proof` its command (else its quote) and its exits on the
# reviewed commit and on base (NULL where none ran), `replayed` ak's word on a replay, `reason`
# why it was weighed down or conceded, and a dispute's `outcome`, upheld or conceded. A finding
# ends where its last row (same run, path and proof) does: fixed by its replay, or still a
# finding at the budget.  `inside_fix` says whether its line is inside the fixer's last change
# (`prompts.inside_fix`), and `what` the fault in the record's words, so several commands for one
# count once (`review_ends`); each NULL on a row from before that column.
# For a new blocker: base passes, the change broke it; both fail and the citation is
# `present`, the task asked for it; both fail without one, neither is shown.  18-23 Dec 2026,
# 6,410 blockers: 64%, 32%, 4%.  78 of 2,956 failed reviews rested on the last alone, nearly all
# 15 read naming a defect in the change's own lines, so all three block alike.  Four trial
# columns (`base_comparison`, `citation_status`, `same_failure_excerpt` and
# `same_submission_excerpt`) were kept for a week and dropped on 25 Dec 2026: on 96 blocking
# findings judged by hand, no rule built on them dropped the unjustified ones without dropping
# justified ones too, no code read them, and `base_comparison` follows from `commit_exit` and
# `base_exit`.
FINDINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS findings (
    run_id TEXT,
    review_id TEXT,
    round INTEGER,
    path TEXT,
    line INTEGER,
    handed TEXT,
    kind TEXT,
    proof TEXT,
    commit_exit INTEGER,
    base_exit INTEGER,
    replayed TEXT,
    reason TEXT,
    outcome TEXT,
    at REAL
)
"""
FINDING_MIGRATIONS = (("inside_fix", "INTEGER"), ("finding_id", "TEXT"), ("what", "TEXT"))

# The owner's time, one row per moment, keyed by harness and conversation as dones are: no
# rename or reused seat name moves it. NULL with no record, an unknown conversation or an older row.
OWNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS owner (
    at REAL,
    kind TEXT,
    waited REAL
)
"""
OWNER_MIGRATIONS = (("conversation", "TEXT"), ("seat", "REAL"))
# A seat's done, one row each, keyed by its harness and conversation so a rename or a reused
# name moves nothing: `began` is the owner's first message there since its previous done, NULL
# where ak cannot know it or the done finished nothing new.  `work` fingerprints the seat's
# finished work at that done (`notify._intent`), NULL on a row from before it.  `seat` is the
# `seat_key` its usage and its done checks name too.  `kept` holds
# since when dones are kept: 0 for a history begun with them, else the moment an older one first
# met them, before which a conversation's dones went unrecorded.
DONES_SCHEMA = """
CREATE TABLE IF NOT EXISTS dones (
    conversation TEXT,
    at REAL,
    began REAL
)
"""
DONE_MIGRATIONS = (("work", "TEXT"), ("seat", "REAL"))
KEPT_SCHEMA = "CREATE TABLE IF NOT EXISTS kept (since REAL)"
# The runs a seat started between its owner's first message and its done, one row each: the
# changes whose going live is the intent's.
DONE_RUNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS done_runs (
    conversation TEXT,
    at REAL,
    run_id TEXT
)
"""
# A seat's done check that reached a result (`done_check.main`), one row each: a seat is checked
# many times before each done, and the checks that find a gap are those no done follows.
# `model` and `effort` are the seat's orchestrator as its record named them when the check ended,
# NULL where it named none; `gaps` the owner's asks it found not in the work, 0 for none.
DONE_CHECKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS done_checks (
    session TEXT,
    model TEXT,
    effort TEXT,
    at REAL,
    gaps INTEGER
)
"""
# As for a run's roles, keep the harness and model id of both checker and orchestrator.
# The fingerprint compares only the owner's words and plan, whatever the turn saw beside them.
# The counts are the checking turn's, its models summed, NULL where it reported none ak can read.
# `seat` comes after them, so a table that has it has them.
# `asks_once` is 1 where what several models found missing from the same ask on counts as one in
# `gaps`, NULL on a row from before it, which may count it once for each.
DONE_CHECK_MIGRATIONS = (("checker", "TEXT"), ("checker_harness", "TEXT"), ("checker_model", "TEXT"),
                         ("seconds", "REAL"), ("fingerprint", "TEXT"),
                         ("orchestrator_harness", "TEXT"), ("orchestrator_model", "TEXT"),
                         ("input", "INTEGER"), ("cache_write", "INTEGER"),
                         ("cache_read", "INTEGER"), ("output", "INTEGER"), ("seat", "REAL"),
                         ("asks_once", "INTEGER"))
# Each meter of every fresh reading a probe or a worker turn took (`usage._keep`), as read and
# at the moment it was measured: state/usage.json keeps only the latest reading, and setting a
# plan's meter against the tokens spent on it takes the readings over time.  `account` is
# `default` for the usual login; `source` is `probe`, a spent reset's reading too, or `turn`;
# `plan` is the login's as `usage.plan_on` named it then (the reading's own where it named one,
# else state/logins.json's), so a changed plan starts readings of its own, NULL where neither
# named one or on a row from before it; `scope` the
# model or surface whose own cap the meter is, as its provider names it, NULL for a meter every
# model shares or on a row from before it.  A reading kept already, the same meter at the same
# moment, adds nothing: so of two caps of one name read at one moment one is kept, which the
# owner, 21 Nov 2026, left so, no provider of theirs naming two.
METER_READINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS meter_readings (
    provider TEXT,
    account TEXT,
    meter TEXT,
    used REAL,
    resets_at REAL,
    window_secs REAL,
    at REAL,
    source TEXT,
    PRIMARY KEY (provider, account, meter, at)
)
"""
METER_READING_MIGRATIONS = (("plan", "TEXT"), ("scope", "TEXT"))
READINGS_KEPT_FOR = 35 * 86400     # five weeks of meters, machines and worker launches


# One row per model a worker turn's harness reported its tokens by (`Harness.turn_usage`),
# written with the turn's sum in `runs`: `turn` its directory as `counted_turns` names it,
# `account` the login it ran on, `model` NULL where it named none, `began` and `at` when it
# started and ended.  Where its harness totals a session, each count is what that total exceeds
# the rows the run keeps for the session's earlier turns, never below 0.
# `machine` is where the turn ran, as its kept readings name it (`readings.py`: this host's own
# name or the listed machine name), NULL on a row from before it.
TURN_USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS turn_usage (
    turn TEXT,
    run_id TEXT,
    role TEXT,
    account TEXT,
    model TEXT,
    began REAL,
    at REAL,
    input INTEGER,
    cache_write INTEGER,
    cache_read INTEGER,
    output INTEGER
)
"""
TURN_USAGE_MIGRATIONS = (("machine", "TEXT"),)
# In a run's directory: a folder holding one JSON line per turn launch (`log.jsonl`), naming the
# turn's path inside its run directory and the machine it launched on.  Stored outside `out_dir`
# in a folder `box.command` masks empty and read-only, so an adapter cannot collide with, corrupt
# or spoof it even in a `--no-worktree` HOME checkout.
TURN_MACHINES = "turn-machines"


_TABLE_MIGRATIONS = (
    ("runs", MIGRATIONS), ("phases", PHASE_MIGRATIONS), ("checks", CHECK_MIGRATIONS),
    ("reviews", REVIEW_MIGRATIONS), ("findings", FINDING_MIGRATIONS), ("owner", OWNER_MIGRATIONS),
    ("dones", DONE_MIGRATIONS), ("done_checks", DONE_CHECK_MIGRATIONS),
    ("meter_readings", METER_READING_MIGRATIONS), ("turn_usage", TURN_USAGE_MIGRATIONS),
)
_SCHEMA_TABLES = frozenset((
    "kept", "runs", "phases", "checks", "test_reds", "conflicts", "reviews", "findings",
    "owner", "dones", "done_runs", "done_checks", "meter_readings", "turn_usage",
))
_AK_TABLES = _SCHEMA_TABLES | {"seat_sources", "seat_usage", "seat_turns", "seat_turn_models"}
_SCHEMA_INDEXES = frozenset((
    "finished_runs_by_repo", "checks_run_id", "checks_repository_id", "turn_usage_run_id",
    "checks_split_times", "checks_split_runs", "suite_keys_by_repo", "measured_peaks",
    "findings_run_round", "running_runs", "meter_readings_at",
))


def path():
    """The history database follows the configured HOME, including test homes."""
    return config.HOME / "history.db"


def _date_only_peaks(db):
    return [row[2] for row in db.execute("PRAGMA index_info(measured_peaks)")] == ["finished_at"]


def _connect(*, readonly=False):
    if readonly:
        database = path()
        try:
            resolved = database.resolve()
        except RuntimeError as exc:
            # Python 3.11's `Path.resolve()` raises `RuntimeError` on a symlink loop and
            # `RecursionError` (a `RuntimeError` subclass) on a deep symlink cycle.
            raise OSError(errno.ELOOP, str(exc)) from exc
        connection = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True, timeout=2)
        connection.create_function("suite_run", 2, suite_run)     # what REAL_WORK reads by
        return connection
    connection = waiter.connect(path())
    if not _needs_migration(connection, writing=True):
        return connection
    connection.execute(KEPT_SCHEMA)
    # Read before `runs` is made, in the statement that writes it, so two first connects agree;
    # committed at once, as the tables below are made outside a transaction.
    if not connection.execute("SELECT 1 FROM kept").fetchone():
        connection.execute("INSERT INTO kept (since) SELECT CASE WHEN EXISTS (SELECT 1 FROM sqlite_master "
                           "WHERE name = 'runs') THEN ? ELSE 0 END WHERE NOT EXISTS (SELECT 1 FROM kept)",
                           (time.time(),))
        connection.commit()
    connection.execute(SCHEMA)
    connection.execute(PHASES_SCHEMA)
    connection.execute(CHECKS_SCHEMA)
    connection.execute(TEST_REDS_SCHEMA)
    connection.execute(CONFLICTS_SCHEMA)
    connection.execute(REVIEWS_SCHEMA)
    connection.execute(FINDINGS_SCHEMA)
    connection.execute(OWNER_SCHEMA)
    connection.execute(DONES_SCHEMA)
    connection.execute(DONE_RUNS_SCHEMA)
    connection.execute(DONE_CHECKS_SCHEMA)
    connection.execute(METER_READINGS_SCHEMA)
    connection.execute(TURN_USAGE_SCHEMA)
    # Once `checks` has `timings_complete`, `verification_result` reads a line's decisions newest
    # first, which without this index spends its budget on other lines. So it comes before the column.
    from . import landing_history
    landing_history._optional(connection, lambda db: db.execute(landing_history._WINDOW_INDEX))
    for table, migrations in _TABLE_MIGRATIONS:
        have = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        for name, kind in migrations:
            if name not in have:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    connection.execute("CREATE INDEX IF NOT EXISTS finished_runs_by_repo ON runs(repo, run_id) "
                       "WHERE finished_at IS NOT NULL")
    connection.execute("CREATE INDEX IF NOT EXISTS running_runs ON runs(run_id) "
                       "WHERE final_state='running'")
    with connection:
        if _date_only_peaks(connection):
            connection.execute("BEGIN")  # sqlite3 doesn't start a transaction for DDL.
            connection.execute("DROP INDEX measured_peaks")
        connection.execute("CREATE INDEX IF NOT EXISTS measured_peaks "
                           "ON runs(finished_at, run_id, peak_rss_mb, final_state, repo) "
                           "WHERE finished_at IS NOT NULL AND peak_rss_mb > 0")
    connection.execute("CREATE INDEX IF NOT EXISTS suite_keys_by_repo "
                       "ON runs(repo, suite_repository_id) WHERE suite_repository_id IS NOT NULL")
    connection.execute("CREATE INDEX IF NOT EXISTS checks_run_id ON checks(run_id)")
    connection.execute("CREATE INDEX IF NOT EXISTS turn_usage_run_id ON turn_usage(run_id)")
    # Keep whole-history reports from following this index back to every row.
    connection.execute("CREATE INDEX IF NOT EXISTS findings_run_round "
                       "ON findings(run_id, round) WHERE run_id IS NOT NULL")
    # Expire readings under the writer lock without scanning five weeks of other logins.
    connection.execute("CREATE INDEX IF NOT EXISTS meter_readings_at "
                       "ON meter_readings(at) WHERE at IS NOT NULL")
    connection.execute("CREATE INDEX IF NOT EXISTS checks_repository_id ON checks(repository_id) "
                       "WHERE repository_id IS NOT NULL")
    connection.execute("CREATE INDEX IF NOT EXISTS checks_split_times "
                       f"ON checks(finished_at DESC, started_at, run_id) WHERE {_SHARD_TIMES}")
    connection.execute("CREATE INDEX IF NOT EXISTS checks_split_runs "
                       f"ON checks(run_id, finished_at DESC, started_at) WHERE {_SHARD_TIMES}")
    _index_sharded_runs(connection)
    # SQLite drops a column from 3.35 on: an older one keeps them, which nothing reads or writes
    if sqlite3.sqlite_version_info >= (3, 35):
        for name in set(DROPPED) & {row[1] for row in connection.execute("PRAGMA table_info(runs)")}:
            connection.execute(f"ALTER TABLE runs DROP COLUMN {name}")
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version < 2:
        _apply_token_recounts(connection, _recount_tokens(connection))
    if version < 3:
        _drop_forked_codex_totals(connection)
    return connection


_SHARD_TRIGGERS = (
    ("shards_add_check", "INSERT ON checks", "NEW"),
    ("shards_drop_check", "DELETE ON checks", "OLD"),
    ("shards_move_check", "UPDATE OF run_id ON checks", "OLD"),
    ("shards_change_check", "UPDATE OF run_id, command, started_at, finished_at ON checks", "NEW"),
    ("shards_add_run", "INSERT ON runs", "NEW"),
    ("shards_move_run", "UPDATE OF run_id ON runs", "NEW"),
)


def _shards_indexed(db, indexes):
    # Dropping checks takes its triggers with it but leaves the index on runs.
    if "sharded_runs" not in indexes:
        return False
    triggers = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    return all(name in triggers for name, _, _ in _SHARD_TRIGGERS)


def _index_sharded_runs(db):
    # Neither the project's runs nor the sharded runs alone bound the work.
    # Index their intersection, including checks imported before their run.
    if _shards_indexed(db, _indexes(db)):
        return
    present = ("EXISTS (SELECT 1 FROM checks INDEXED BY checks_split_runs "
               f"WHERE run_id=runs.run_id AND {_SHARD_TIMES})")
    refresh = f"UPDATE runs SET has_shards={present} WHERE has_shards IS NOT {present}"
    with db:
        db.execute(refresh)
        # Separate equality probes keep stale statistics from scanning runs on each finish.
        for name, event, key in _SHARD_TRIGGERS:
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} "
                       f"BEGIN {refresh} AND run_id={key}.run_id; END")
        db.execute("CREATE INDEX IF NOT EXISTS sharded_runs ON runs(repo, run_id) WHERE has_shards=1")


def _recount_tokens(connection):
    """Yield repairs to recorded prefixes of kept turns, leaving unmatched totals alone."""
    from .harness import reported_tokens, turn_token_counts
    columns = {row[1] for row in connection.execute("PRAGMA table_info(runs)")}
    if not {"executor_tokens", "reviewer_tokens"} <= columns:
        return
    rows = connection.execute("SELECT run_id, executor_tokens, reviewer_tokens FROM runs").fetchall()
    for run_id, executor, reviewer in rows:
        recorded = {"executor": executor, "reviewer": reviewer}
        raw, corrected, matched = dict.fromkeys(recorded, 0), dict.fromkeys(recorded, 0), {}
        run_dir = config.RUNS / run_id
        counts = turn_token_counts(run_dir)
        for path in event_paths(run_dir):
            total, spent = counts.get(path, (None, None))
            if total is None:
                total = spent = reported_tokens(path.parent)
            if total is None:
                continue
            # All other worker turns, including landing fixers, count as executor work.
            role = "reviewer" if path.parent.name.startswith("reviewer") else "executor"
            raw[role] += total
            corrected[role] += spent
            # A log can flush before its finally block adds usage. Only a prefix matching
            # the row's old total identifies which reports were already recorded.
            if raw[role] == recorded[role]:
                matched[role] = corrected[role]
        for role, amount in matched.items():
            if amount != recorded[role]:
                yield role, amount, run_id


def _apply_token_recounts(connection, repairs):
    for role, amount, run_id in repairs:
        connection.execute(f"UPDATE runs SET {role}_tokens=? WHERE run_id=?", (amount, run_id))
    connection.execute("PRAGMA user_version=2")
    connection.commit()


# Codex 0.178 forked rollouts started on their parent's running total (`codex.seat_token_usage`),
# filing billions of tokens on one step.  No single request reaches 2,000,000 tokens (the largest
# context window is 1,000,000), so older Codex `seat_usage` rows above that go once.
MAX_CODEX_STEP_TOKENS = 2_000_000


def _drop_forked_codex_totals(connection):
    if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seat_usage'").fetchone():
        connection.execute(
            "DELETE FROM seat_usage WHERE event GLOB 'codex:*' "
            "AND typeof(tokens) IN ('integer', 'real') AND tokens > ?",
            (MAX_CODEX_STEP_TOKENS,))
    connection.execute("PRAGMA user_version=3")
    connection.commit()


def _ensure_tokens_recounted():
    """Recount on a read only when a repair is proven, without migrating unrelated schema."""
    # Retry a failed open, but don't repeat a whole scan for an unreadable row
    # or a repair we can't write.
    scan_started = False
    try:
        if not path().exists():
            return False
        with _writing():
            with contextlib.closing(_connect(readonly=True)) as connection:
                if connection.execute("PRAGMA user_version").fetchone()[0] >= 2:
                    return True
                scan_started = True
                repairs = list(_recount_tokens(connection))
            if repairs:
                with contextlib.closing(waiter.connect(path())) as connection:
                    _apply_token_recounts(connection, repairs)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass
    return scan_started


@contextlib.contextmanager
def _writing():
    """One writer of history.db at a time (`waiter.writing`), and one thread of this process."""
    path().parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, waiter.writing(path()):
        yield


def _write(fn, log=None, check=None):
    """Run one database mutation; history can never make a run fail.  `check`, asked once no other
    writer is left to wait for, calls it off: then False.  Every writer waits on it, so it opens
    and locks nothing."""
    try:
        with _writing():
            if check and not check():
                return False
            connection = _connect()
            try:
                result = fn(connection)
                connection.commit()
                return result
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError) as exc:
        warn(exc, log)


def warn(exc, log=None):
    with contextlib.suppress(Exception):
        if log is not None:
            log(f"WARN history: {exc}")
        else:
            with (config.HOME / "history.log").open("a") as output:
                output.write(f"WARN history: {exc}\n")


def keep_readings(rows):
    """Add `meter_readings` rows, each its columns in order, and drop those past five weeks
    when one went in: no row to add, or only rows kept already, writes nothing."""
    if not rows:
        return

    def keep(connection):
        if connection.executemany("INSERT OR IGNORE INTO meter_readings VALUES "
                                  "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows).rowcount > 0:
            connection.execute("DELETE FROM meter_readings WHERE at < ?",
                               (time.time() - READINGS_KEPT_FOR,))
    _write(keep)


def sandbox(repo):
    """Whether a repository is a test suite's throwaway, whose runs teach nothing about work.

    The suites clone `agentkit-smoke`, and make every other repository they run in under some
    HOME's `.agentkit/tmp` -- the caller's, when the suite runs under a HOME of its own.
    """
    if not isinstance(repo, (str, os.PathLike)) or not repo:
        return False
    # Admission asks twice per measured run while holding the slot lock. Most names
    # contain neither possible suite marker, so their parents need no inspection.
    home = ".agentkit"
    if type(repo) is str and SANDBOX_REPO not in repo and home not in repo:
        return False
    path = Path(repo)
    return path.name == SANDBOX_REPO or any(
        parent.name == "tmp" and parent.parent.name == home for parent in path.parents)


def suite_run(run_id, repo, saved=None, *, runs=None):
    """Whether a row is a suite's run, which this agentkit never records and an older one did.

    Only the repository's name reaches the database, so a suite repository under `.agentkit/tmp`
    is known by the path its run's own record saved: read, never written back.  When `saved` is
    given, record each non-sandbox saved repo path by `run_id` so the caller reuses that read.
    """
    if sandbox(repo):
        return True
    if runs is None:
        runs = config.RUNS
    # Ordinary IDs name one child. Avoid building a Path for each peak under the slot lock.
    # Older compound spellings still need Path's normalisation to match the saved record.
    name = str(run_id)
    directory = os.path.join(runs, name) if name and name != "." and os.sep not in name else runs / name
    checkout = record.saved_repo(directory)
    if sandbox(checkout):
        return True
    if saved is not None and checkout is not None:
        saved[run_id] = checkout
    return False


def _repo_name(repo):
    """Checkout folder name as SQLite text, or None when it has no UTF-8 spelling."""
    try:
        return Path(repo).name.encode("utf-8", "surrogateescape").decode("utf-8")
    except (TypeError, UnicodeError):
        return None


def run_repo(state):
    """The checkout a run's row is named after: its project's, as its launch recorded it, for one
    folder can hold worktrees of several projects in turn; else the one it works in, as for a
    test's throwaway, which git may call a worktree of a real project (`sandbox`)."""
    repo = state.get("repo")
    return (repo and not sandbox(repo) and state.get("project")) or repo


def suite_repository(repo):
    """The suite_times key of the recorded checkout, unknown until a strict read succeeds."""
    checkout = _checkout_path(os.fspath(repo) if isinstance(repo, os.PathLike) else repo)
    if checkout is None:
        return None
    try:
        return gitcall.repository_ids(checkout, strict=True)[1]
    except (config.Error, OSError, ValueError):
        return None


def start_run(run_id, *, repo=None, name=None, executor=None, reviewer=None, rounds_used=0,
              started_at=None, session=None, task_words=None, task_points=None,
              task_checks=None, task_files=None, orchestrator=None, orchestrator_effort=None,
              orchestrator_harness=None, orchestrator_model=None,
              change=None, kind=None, plan_line=None, no_review=None, policy=None, log=None):
    """Create or refresh the durable row written before a run does work.

    A sandbox's run is never recorded: the row a launch wrote before its repository was known
    goes, and every later write finds no row to change.  The orchestrator is the launching
    seat's at the first write, whatever that seat runs by a resume.  `change` names the
    change the run belongs to (its PR, or the run it continues), which the scoreboard groups
    runs by.  `plan_line`, `orchestrator_effort`, `orchestrator_harness` and
    `orchestrator_model` stay as they were at the first write, and
    `policy`, the limits the run's record holds (`run.prepare`), as the first write that has
    them: JSON, keys sorted, NULL until then.  A new row is followed for breaks and landing
    flakes, none yet 0 and '', where a row from before they were recorded keeps NULL: unknown,
    not unbroken.
    """
    if sandbox(repo):
        def forget(connection):
            connection.execute("DELETE FROM runs WHERE run_id=?", (run_id,))
            connection.execute("DELETE FROM phases WHERE run_id=?", (run_id,))
        _write(forget, log)
        return
    started_at = time.time() if started_at is None else started_at
    suite = suite_repository(repo)    # Git may wait, so read before taking the history lock
    # Ordinary reports and learning still group repositories by folder name, `name`'s (`run_repo`).
    repo = _repo_name(name or repo) if repo else None
    values = (run_id, repo, executor, reviewer, rounds_used, "running", None, started_at,
              None, 0.0, 0.0, 0.0, 0.0, None, None, None, None, session,
              task_words, task_points, task_checks, task_files, orchestrator, 0.0, 0.0, 0.0, 0.0,
              change, 0, "", kind, 0, plan_line, no_review, orchestrator_effort,
              orchestrator_harness, orchestrator_model,
              None if policy is None else json.dumps(policy, sort_keys=True), suite)

    def insert(connection):
        connection.execute(
            "INSERT INTO runs (run_id, repo, executor, reviewer, rounds_used, final_state, verdict, "
            "started_at, finished_at, executor_seconds, done_when_seconds, reviewer_seconds, "
            "merge_seconds, total_seconds, executor_tokens, reviewer_tokens, peak_rss_mb, session, "
            "task_words, task_points, task_checks, task_files, orchestrator, "
            "slot_wait_seconds, suite_wait_seconds, merge_wait_seconds, lander_wait_seconds, change, "
            "landing_breaks, broke_after_merge, kind, landing_flakes, plan_line, no_review, "
            "orchestrator_effort, orchestrator_harness, orchestrator_model, policy, suite_repository_id) "
            f"VALUES ({','.join('?' * len(values))}) "
            "ON CONFLICT(run_id) DO UPDATE SET repo=COALESCE(excluded.repo,runs.repo), "
            "suite_repository_id=COALESCE(runs.suite_repository_id,excluded.suite_repository_id), "
            "executor=COALESCE(excluded.executor,runs.executor), reviewer=COALESCE(excluded.reviewer,runs.reviewer), "
            "rounds_used=excluded.rounds_used, final_state='running', verdict=NULL, "
            "finished_at=NULL, total_seconds=NULL, "
            "session=COALESCE(excluded.session,runs.session), "
            "task_words=COALESCE(excluded.task_words,runs.task_words), "
            "task_points=COALESCE(excluded.task_points,runs.task_points), "
            "task_checks=COALESCE(excluded.task_checks,runs.task_checks), "
            "task_files=COALESCE(excluded.task_files,runs.task_files), "
            "orchestrator=COALESCE(runs.orchestrator,excluded.orchestrator), "
            "change=COALESCE(excluded.change,runs.change), "
            "kind=COALESCE(excluded.kind,runs.kind), "
            "no_review=COALESCE(excluded.no_review,runs.no_review), "
            "policy=COALESCE(runs.policy,excluded.policy)", values)

    _write(insert, log)


def run_key(value):
    """The SQLite TEXT `runs.run_id` key `update_run(value, ...)` matches, or None."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value) if -2**63 <= value < 2**63 else None
    if isinstance(value, float):
        if math.isnan(value):
            return None
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            return db.execute("SELECT CAST(? AS TEXT)", (value,)).fetchone()[0]
    return None


def merge_matches(run_id, current, connection=None):
    """Compare only facts the row already has. Read the record after the row, since another
    follower can have recorded the first live time while this probe was running."""
    if connection is None:
        try:
            with contextlib.closing(_connect(readonly=True)) as db:
                return merge_matches(run_id, current, db)
        except (OSError, sqlite3.Error, ValueError):
            return False
    have = {row[1] for row in connection.execute("PRAGMA table_info(runs)")}
    fields = ", ".join(key if key in have else "NULL"
                       for key in ("repo", "finished_at", "merge_sha", "live_at"))
    row = connection.execute(f"SELECT {fields} FROM runs WHERE run_id=?", (run_id,)).fetchone()
    state = current()
    if not row:
        return False
    repo, finished, sha, live = row

    def agrees(stamp, saved):
        return (stamp is None or record.finite_number(stamp)) and (saved is None or saved == stamp)

    return ((repo is None or repo == _repo_name(run_repo(state)))
            and agrees(state.get("finished_at"), finished)
            and (sha is None or sha == record.merge_sha(state))
            and agrees(state.get("live_at"), live))


def update_run(run_id, *, log=None, check=None, accept=None, **fields):
    """Update known row fields, silently retaining unknown state keys; False where `check` called it off."""
    def update(connection):
        if not accept or accept(connection):
            _update(connection, run_id, fields)
    return _write(update, log, check)


def reopen_delivery(run_id, *, log=None):
    """Clear a finished, unmerged PASS row's obsolete ending when a delivery retry starts."""
    # Narrow UPDATE rather than `start_run` so `change`, approvals, role attribution and retry
    # evidence stay intact, and a missing, stopped or already-merged row is left untouched.
    _write(lambda connection: connection.execute(
        "UPDATE runs SET final_state='running', verdict=NULL, finished_at=NULL, total_seconds=NULL "
        "WHERE run_id=? AND final_state='pass' AND (verdict IS NULL OR verdict='PASS') "
        "AND merge_sha IS NULL AND merge_observed_at IS NULL "
        "AND changed_lines IS NULL AND live_at IS NULL",
        (run_id,)), log)


def blame_merge(sha, source, *, log=None):
    """Mark the run that merged `sha` broken after merge, once; return its id, if known."""
    def blame(connection):
        row = connection.execute("SELECT run_id FROM runs WHERE merge_sha=?", (sha,)).fetchone()
        if row:
            connection.execute("UPDATE runs SET broke_after_merge=? WHERE run_id=? "
                               "AND COALESCE(broke_after_merge,'')=''", (source, row[0]))
            return row[0]
    return _write(blame, log)


def merged_runs(shas, *, log=None):
    """Each `(merge_sha, run_id)` in `runs` for the commits named in `shas`."""
    wanted = list(dict.fromkeys(shas))
    if not wanted:
        return []
    try:
        with contextlib.closing(_connect(readonly=True)) as connection:
            rows = [row for start in range(0, len(wanted), 500)
                    for chunk in (wanted[start:start + 500],)
                    for row in connection.execute(
                        f"SELECT merge_sha, run_id FROM runs WHERE merge_sha IN ({','.join('?' * len(chunk))})",
                        chunk).fetchall()]
        return [(sha, run_id) for sha, run_id in rows if sha and run_id]
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        if log is not None:
            log(f"WARN history: could not look up reverted commits: {exc}")
        return []


def rewrote(seats, plan_line, *, log=None):
    """Stamp `check_rewritten_at`, once, on each run `seats` launched for `plan_line` (`plan.link`)
    that went live within `REWRITE_WINDOW` before now.  Where no history stands no run went live,
    and none is made."""
    try:
        if not path().exists():
            return
    except OSError:
        return
    now = time.time()
    _write(lambda connection: connection.execute(
        "UPDATE runs SET check_rewritten_at = ? WHERE check_rewritten_at IS NULL "
        "AND live_at BETWEEN ? AND ? AND plan_line = ? "
        f"AND session IN ({','.join('?' * len(seats))})",
        (now, now - REWRITE_WINDOW, now, plan_line, *seats)), log)


def first_review(run_id, lines, *, log=None):
    """Record the lines a change's first review reads, once: a review resumed before its verdict,
    the work grown or the target moved meanwhile, keeps the size first read."""
    _write(lambda connection: connection.execute(
        "UPDATE runs SET first_review_lines=COALESCE(first_review_lines,?) WHERE run_id=?",
        (lines, run_id)), log)


def approved(run_id, at, head, *, log=None):
    """Keep when ak first stood behind a PASS of this run and the commit it passed, together and
    once: written as ak stands behind it, before joining the chosen tests or any verdict is
    known, so a run stopped meanwhile keeps it.  NULL on a run never approved, or approved before
    this was kept."""
    _write(lambda connection: connection.execute(
        "UPDATE runs SET first_approved_at=?, first_approved_head=? "
        "WHERE run_id=? AND first_approved_at IS NULL", (at, head, run_id)), log)


def observed_merge(run_id, at, *, line_since=None):
    """Keep the first local save of a reviewed merge together with any wait it closes.
    Once run.json says merged, a later save cannot recover either measurement."""
    def keep(connection):
        if line_since is not None:
            waiter.add_wait(connection, run_id, "merge", max(0.0, at - line_since), line_since, at)
        connection.execute(
            "UPDATE runs SET merge_observed_at=? WHERE run_id=? AND merge_observed_at IS NULL",
            (at, run_id))
    _write(keep)


def rolled_back(repo, sha, restored, at, *, log=None):
    """Keep when a completed automatic rollback of `repo` from `sha` to `restored` was confirmed,
    once, on the one run observed merging `sha` there; with none, several or times out of order,
    nothing. It says neither that the run caused the failure nor that `restored` is healthy."""
    if not (type(sha) is type(restored) is str and sha != restored and len(sha) == len(restored)
            and all(re.fullmatch("(?!0+$)(?:[0-9a-f]{40}|[0-9a-f]{64})", commit)
                    for commit in (sha, restored))
            and type(at) in (int, float) and at < 2**63):    # what SQLite can hold
        return
    observed = "repo=:repo AND merge_sha=:sha AND merge_observed_at IS NOT NULL"
    _write(lambda connection: connection.execute(
        f"UPDATE runs SET rolled_back_at=:at, restored_sha=:restored WHERE {observed} "
        f"AND (SELECT COUNT(*) FROM runs WHERE {observed})=1 "
        "AND rolled_back_at IS NULL AND restored_sha IS NULL "
        "AND started_at BETWEEN 0 AND merge_observed_at "
        "AND COALESCE(finished_at, started_at) BETWEEN started_at AND COALESCE(live_at, :at) "
        "AND COALESCE(live_at, merge_observed_at) BETWEEN merge_observed_at AND :at",
        {"repo": _repo_name(repo), "sha": sha, "restored": restored, "at": at}), log)


def _update(connection, run_id, fields):
    allowed = {"repo", "executor", "reviewer", "rounds_used", "final_state", "verdict",
               "started_at", "finished_at", "executor_seconds", "done_when_seconds",
               "reviewer_seconds", "merge_seconds", "total_seconds", "executor_tokens",
               "reviewer_tokens", "peak_rss_mb", "session", "task_words", "task_points",
               "task_checks", "task_files", "orchestrator", "changed_lines", "live_at",
               "rules_bytes", "merge_sha", "parked_at", "broke_after_merge", "own_orchestrator",
               "executor_effort", "executor_harness", "executor_model",
               "reviewer_effort", "reviewer_harness", "reviewer_model",
               "own_orchestrator_effort", "kind", "landing_breaks", "landing_flakes", "no_review"}
    fields = {key: value for key, value in fields.items() if key in allowed}
    if not fields:
        return
    for key in fields:
        if key in ROLE_FIELDS:
            fields[key] = (config._text(fields[key]) if key.endswith("_model")
                           else config._word(fields[key]))
    if "repo" in fields and fields["repo"]:
        fields["repo"] = _repo_name(fields["repo"])
    columns = ", ".join(f"{key}=?" for key in fields)
    values = [fields[key] for key in fields]
    connection.execute(f"UPDATE runs SET {columns} WHERE run_id=?", [*values, run_id])


def add_seconds(run_id, step, seconds, *, connection=None, log=None):
    """Add one completed step duration to its cumulative column, in the transaction of a caller
    that has the writer's turn (`connection`) or in a write of its own."""
    column = STEP_COLUMNS.get(step)
    if column is None or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        return

    def add(connection):
        connection.execute(f"UPDATE runs SET {column}=COALESCE({column},0)+? WHERE run_id=?",
                           (max(0.0, seconds), run_id))

    add(connection) if connection else _write(add, log)


def add_wait(run_id, wait, seconds, at=None, *, began=None, kind=None, log=None):
    """Add a wait's seconds, counted up to `at`, to its column and end its phase row there: the
    row of the wait that began at `began`, a wait counted whole without it.  A row from before
    the columns stays unrecorded."""
    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        return
    seconds = max(0.0, seconds)
    at = time.time() if at is None else at
    began = at - seconds if began is None else began
    if wait == "slot" and kind is None:
        kind = (record.read_state(config.RUNS / str(run_id)) or {}).get("slot_wait_kind")
    _write(lambda connection: waiter.add_wait(connection, run_id, wait, seconds, began, at, kind), log)


def gate_holds():
    """Last counted hold of each gate, retained when its run directory is collected."""
    try:
        with contextlib.closing(_connect(readonly=True)) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(phases)")}
            kind = "wait_kind" if "wait_kind" in columns else "NULL"
            last = {}
            for phase, reason, at in connection.execute(
                f"SELECT phase, {kind}, MAX(ended_at) "
                "FROM phases WHERE phase IN ('slot wait', 'suite wait', 'lander wait') "
                f"AND ended_at > started_at GROUP BY phase, {kind}"):
                name = SLOT_GATES.get(reason) if phase == "slot wait" else "suite turns"
                if name:
                    last[name] = max(last.get(name, at), at)
            return last
    except (OSError, sqlite3.Error):
        return {}


def _selected_times(times):
    """Keep a clean group's exact test labels and seconds together or none of them. A test that ran
    without a time of its own (`suite_times.selected`) keeps None."""
    try:
        if type(times) is not dict or not times:
            return None
        import zlib
        from .verification_selection import RECEIPT

        # Bound the input before making a JSON copy, then count the actual UTF-8 bytes.
        remaining = RECEIPT
        for name, seconds in times.items():
            if (type(name) is not str or len(name) > remaining
                    or not re.fullmatch(r"[^\s\0\ufffd]+", name)
                    or seconds is not None and (type(seconds) not in (int, float) or seconds < 0)):
                return None
            remaining -= len(name)
        if not 0 < math.fsum(seconds or 0 for seconds in times.values()) < math.inf:
            return None
        raw = json.dumps(times, ensure_ascii=False, separators=(",", ":")).encode()
        return zlib.compress(raw) if len(raw) <= RECEIPT else None
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None


def _early_failures(code, names):
    """Keep a speculative tip repeat's unique sorted test digests, or None on any invalid input."""
    try:
        if type(names) not in (list, tuple) or not names:
            return None
        from . import gate, landing_history
        if not gate.ran_to_end(code) or len(names) > landing_history._ALERT_ITEMS:
            return None
        payload = json.dumps(landing_history._digests(names), separators=(",", ":"))
        return payload if len(payload) <= landing_history._PAYLOAD_BYTES else None
    except (gitcall.Stopped, record.StopRequested):
        raise
    except Exception:
        return None


@contextlib.contextmanager
def check(checked, command, requested_at, place=None, narrow=False, changes=False, *,
          guard=None, accept=None):
    """The row of one check (`CHECKS_SCHEMA`), written as it starts, so a check that never
    returns -- killed, interrupted, its process gone -- keeps one: the caller sets in the dict
    this yields the `exit` it returned and, for a command reaped here, what it used
    (`box.reaped`, and `box_cpu_seconds` for a supervised box), and its end is written however
    the block ends, at `finished_at` where the caller read its reports after that.
    `checked` is its `(run directory, round, kind, tree)`, optional `split_id` last (written on insert), None for a check that leaves none,
    `place` this host unless named, and `narrow` true for a narrowed re-run that hands back to
    the whole set if it passes (so `check_passed` never reads it as a pass of the whole check).
    With `changes`, a live probe's, the row comes as it ends, and only where its answer is new
    (`_changed`): a merge is asked every 15 seconds until it is live and well, which was 47,506
    of a day's 56,703 rows, 432 of them with something new to say (28 Dec 2026).
    Its optional guard can still reject the answer inside the write, even on a repeat or
    where `accept` declined the receipt.
    A run with no row keeps no checks. After the write, `check` identifies the recorded row
    for measurements that arrive later (`helper_costs`)."""
    ended, row = {}, None
    if checked is not None:
        run_dir, *rest = checked
        split_id = rest[3] if len(rest) > 3 else None
        ended["split_id"] = split_id
        identity = Path(run_dir).name, *rest[:3], command, place or socket.gethostname()
        started = time.time()
        values = (*identity, requested_at, started, int(bool(narrow)), split_id)
        if not changes:
            row = _write(lambda connection: _started(connection, values))
    selected_times = early_failures = None
    try:
        yield ended
        # A change-only check has no row yet. Distinct chosen groups can each look like a rerun.
        if (row and "selected" in ended and not narrow and identity[2] == "chosen"
                and type(ended.get("exit")) is int and ended["exit"] == 0):
            selected_times = _selected_times(ended["selected"])
        if (row and "early_failures" in ended and narrow and identity[2] == "tip"
                and type(code := ended.get("exit")) is int and code != 0):
            early_failures = _early_failures(code, ended["early_failures"])
    finally:
        if row or checked is not None and changes:
            def finish(connection):
                nonlocal row
                if changes:
                    try:
                        if not accept or accept(connection):
                            row = _changed(connection, values, ended.get("exit"))
                    finally:
                        if guard:
                            guard()
                    if not row:
                        return
                finished = ended.get("finished_at") or time.time()
                saved = connection.execute(
                    "UPDATE checks SET exit=?, cpu_seconds=?, peak_mb=?, prepare_seconds=?, "
                    "repository_id=?, split_id=?, box_cpu_seconds=?, timings_complete=?, "
                    "selected_times=?, early_failures=?, finished_at=? WHERE rowid=?",
                    (*map(ended.get, ("exit", "cpu_seconds", "peak_mb", "prepare_seconds",
                                      "repository_id", "split_id", "box_cpu_seconds",
                                      "timings_complete")),
                     selected_times, early_failures, finished, row))
                if saved.rowcount:
                    return row, started, finished, *identity
            saved = _write(finish)
            if row:
                ended["check"] = saved


def helper_costs(pieces):
    """Keep a parcel's measurements only on the same completed checks. A rowid can be reused
    and a retry can have the same command, tree and machine."""
    rows = [(*cost, *ended["check"], ended["split_id"], ended.get("repository_id"), ended["exit"])
            for ended, cost in pieces if ended.get("check")]
    if rows:
        _write(lambda db: db.executemany(
            "UPDATE checks SET helper_cpu_seconds=?, helper_peak_mb=? "
            "WHERE rowid=? AND started_at=? AND finished_at=? "
            "AND helper_cpu_seconds IS NULL AND helper_peak_mb IS NULL AND rowid=("
            "SELECT MIN(rowid) FROM checks INDEXED BY checks_run_id "
            "WHERE run_id=? AND round IS ? AND kind=? AND tree IS ? AND command=? AND place=? "
            "AND split_id=? AND repository_id IS ? AND exit=? "
            "AND (repository_id IS NOT NULL OR kind IN ('chosen', 'chosen-rest', 'done-when')) "
            "GROUP BY run_id HAVING COUNT(*)=1)", rows))


def _started(connection, values):
    """The new row's id, or None for a run with no row."""
    # Statistics from a single run can otherwise put a table scan under the writer lock.
    cursor = connection.execute(
        "INSERT INTO checks (run_id, round, kind, tree, command, place, requested_at, started_at, "
        "narrow, split_id, rerun) SELECT run_id, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, EXISTS ("
        "SELECT 1 FROM checks INDEXED BY checks_run_id WHERE run_id=?1 AND tree IS ?4 AND "
        "instr(char(10) || command || char(10), char(10) || ?5 || char(10))) "
        "FROM runs WHERE run_id=?1", values)
    # an insert of no row leaves the connection's last rowid, another table's
    return cursor.lastrowid if cursor.rowcount else None


def _changed(connection, values, exit):
    """The new row's id, or None where the run's last such probe ended in `exit` too. One that can
    prove no merge live (`delivery_latency.PROVEN`: begun once its run had finished, its times in
    order) hides none that can."""
    run, _, kind, tree, command, *_ = values
    last = connection.execute(
        "SELECT exit FROM checks INDEXED BY checks_run_id WHERE run_id=?1 AND kind IS ?2 "
        "AND tree IS ?3 AND command IS ?4 AND started_at<=finished_at "
        "AND started_at>=(SELECT finished_at FROM runs WHERE run_id=?1) ORDER BY rowid DESC LIMIT 1",
        (run, kind, tree, command)).fetchone()
    return None if last == (exit,) else _started(connection, values)


def complete_chosen_groups(splits):
    """One unsplit check or every group of one invocation, in any order."""
    count = len(splits)
    if None in splits:
        return count == 1
    sample = next(iter(splits), None)
    if not isinstance(sample, str):
        return False
    token = sample.partition(":")[0]
    # Only the rows present can bound the set, never a recorded denominator.
    return (re.fullmatch("[0-9a-f]{24}", token) is not None
            and set(splits) == {f"{token}:{k}/{count}" for k in range(1, count + 1)})


def check_passed(run_id, kind, tree, command=None):
    """Whether the last `checks` row for `(run_id, kind, tree)` (and `command`, when given) ended
    green (`exit == 0`, `finished_at` set, and not a narrowed re-run): False on no row, a red,
    narrow, or open one, None inputs, or any read error.

    Each `chosen` go (`roundloop.chosen_tests`) runs one command as one piece (`shard="1/1"`),
    recording the gate's exit after `gate.unnamed` (`None` on a kill) per attempt in insertion
    order (`rowid`), so the last row by `rowid` is the last go's outcome; a grouped go
    (`<token>:<k>/<N>` in `split_id`) passes only once every group `1..N` of that token and
    command ended green.
    """
    if (not run_id or not isinstance(run_id, (str, os.PathLike))
            or not isinstance(kind, str) or not kind or not isinstance(tree, str) or not tree
            or (command is not None and (not isinstance(command, str) or not command.strip()))):
        return False
    try:
        run = Path(run_id).name if isinstance(run_id, os.PathLike) else run_id
        if not run:
            return False
        where, params = "WHERE run_id=? AND kind=? AND tree=?", (run, kind, tree)
        if command is not None:
            where += " AND command=?"
            params += (command,)
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                have = {row[1] for row in connection.execute("PRAGMA table_info(checks)")}
                if command is not None and "command" not in have:
                    return False
                narrow = "narrow" if "narrow" in have else "0"
                split = "split_id" if "split_id" in have else "NULL"
                cmd_col = "command" if "command" in have else "NULL"
                row = connection.execute(
                    f"SELECT exit, finished_at, {narrow}, {split}, {cmd_col} FROM checks "
                    f"{where} ORDER BY rowid DESC LIMIT 1",
                    params).fetchone()
                sid = row and row[3]
                if sid is not None:
                    if not isinstance(sid, str):
                        return False
                    match = re.fullmatch(r"([^:\s/]+):([1-9][0-9]*)/([1-9][0-9]*)", sid)
                    if not match or int(match[2]) > (total := int(match[3])):
                        return False
                    prefix = f"{match[1]}:"
                    group_where, group_params = where, params
                    if command is None and "command" in have:
                        group_where += " AND command IS ?"
                        group_params += (row[4],)
                    latest = {gid: out for gid, *out in connection.execute(
                        f"SELECT split_id, exit, finished_at, {narrow} FROM checks "
                        f"{group_where} AND substr(split_id, 1, ?)=? "
                        "ORDER BY rowid", (*group_params, len(prefix), prefix))}
                    if len(latest) != total:
                        return False
                    want = {f"{prefix}{i}/{total}" for i in range(1, total + 1)}
                    return latest.keys() == want and all(
                        out[0] == 0 and out[1] is not None and not out[2] for out in latest.values())
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return False
    return bool(row and row[0] == 0 and row[1] is not None and not row[2])


def red_only_there(checked, cmds, place):
    """The exit of the last go of the whole list `cmds` on the helper `place` in this run, round
    and kind, where it was red and the next rows are the list green here on its tree, each command
    once and in order, each check begun once the one before it ended; None for anything else, a
    command that took a re-run here and a record lacking any of this included."""
    run_dir, round_no, kind, *_ = checked
    host = socket.gethostname()
    # One command on a helper named as this host is: only a split_id tells its row from a local one.
    alike = place == host and len(cmds) == 1
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            # Elsewhere the last go counts without one: an incomplete newer record hides the older.
            rows = db.execute(
                "SELECT started_at, finished_at, split_id, exit, command, place, tree, narrow "
                "FROM checks INDEXED BY checks_run_id WHERE run_id=?1 AND round=?2 AND kind=?3 "
                "AND rowid>=(SELECT MAX(rowid) FROM checks INDEXED BY checks_run_id WHERE run_id=?1 "
                "AND round=?2 AND kind=?3 AND command=?4 AND place=?5 "
                "AND (split_id IS NOT NULL OR NOT ?7)) ORDER BY rowid LIMIT ?6",
                (Path(run_dir).name, round_no, kind, "\n".join(cmds), place, len(cmds) + 1,
                 alike)).fetchall()
        if not rows:
            return None
        times = [at for row in rows for at in row[:2]]
        _, _, split, code, _, _, tree, narrow = rows[0]
        if (code and tree and narrow == 0 and re.fullmatch(r"[^:\s/]+:1/1", split or "")
                and all(map(math.isfinite, times)) and times == sorted(times)
                and [row[2:] for row in rows[1:]] == [
                    (None, 0, cmd, host, tree, 0) for cmd in cmds]):
            return code
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        pass
    return None


def test_reds(checked, confirmed, flaky, known=()):
    """Keep a suite's named outcomes with its check's identity; a run with no row keeps none,
    and a check none of `known`, the target's own red it let fail (`land.red_part`).  A landing's
    reds are those its verdict blames on a change (`round_audit`), kept once, as
    that verdict is written (`land.check_line`): its checks keep their flakes alone
    (`gate.run_done_when`'s `blamed`), as a check red before the pass finds the test the
    target's own blames nobody, and no row is ever taken out again."""
    if checked is None:
        return
    tests = [(test, 0) for names in confirmed.values() for test in names
             if test not in known and not re.search(r"[\n\ud800-\udfff]", test)]
    tests.extend((test, 1) for test in flaky
                 if test not in known and not re.search(r"[\n\ud800-\udfff]", test))
    if not tests:
        return
    run_dir, round_no, kind, tree, *_ = checked
    at = time.time()
    _write(lambda connection: connection.executemany(
        "INSERT INTO test_reds (run_id, round, kind, tree, test, flaky, at) "
        "SELECT run_id, ?, ?, ?, ?, ?, ? FROM runs WHERE run_id=?",
        [(round_no, kind, tree, test, flake, at, Path(run_dir).name)
         for test, flake in dict.fromkeys(tests)]))


_TIMED_SHARDS = (f"{_SHARD_TIMES} "
                 "AND typeof(started_at) IN ('integer','real') AND abs(started_at)<9e999 "
                 "AND typeof(finished_at) IN ('integer','real') AND abs(finished_at)<9e999")


def _whole_split(db, source, value):
    """Rank complete splits by last finish, then earliest eligible rowid."""
    splits = {}
    # Reject ineligible rows before SQLite hands Python any of their text.
    for rowid, run, tree, command, started, finished in db.execute(
            f"SELECT rowid, run_id, tree, command, started_at, finished_at FROM {source} "
            "AND kind IN ('landing','tip') AND rerun=0 "
            "AND CASE WHEN typeof(exit) IN ('integer','real') "
            f"THEN ran_to_end(exit) END AND {_TIMED_SHARDS} ORDER BY rowid", (value,)):
        share, _, suite = command.partition(" ")
        key = run, tree, suite, share.partition("/")[2]
        splits.setdefault(key, (rowid, []))[1].append((started, finished))
    # A first run holds each share of AK_SHARD=k/N once, so N pieces are all N.
    return max(((max(end for _, end in ran), -first, ran)
                for (*_, count), (first, ran) in splits.items()
                if count == str(len(ran)) != "1"), default=None)


def _split_candidates(db, repo, indexes):
    """Newest finish first, with the project's earliest start even if we stop there."""
    runs = "runs WHERE repo=?1"
    if "checks_split_runs" in indexes and _shards_indexed(db, indexes):
        marked = "runs INDEXED BY sharded_runs WHERE has_shards=1"
        runs = f"{marked} AND repo=?1"
        # Seek only this project's runs when other projects share the time index.
        if db.execute(f"SELECT 1 FROM {marked} AND repo IS NOT ? LIMIT 1", (repo,)).fetchone():
            return db.execute(
                "SELECT run_id, MAX(finished_at) AS latest, MIN(MIN(started_at)) OVER () "
                "FROM checks INDEXED BY checks_split_runs "
                f"WHERE run_id IN (SELECT run_id FROM {runs}) "
                f"AND {_TIMED_SHARDS} GROUP BY run_id ORDER BY latest DESC", (repo,))
    shards = (f"FROM checks INDEXED BY checks_split_times WHERE {_TIMED_SHARDS} "
              f"AND run_id IN (SELECT run_id FROM {runs})")
    return db.execute(f"SELECT run_id, finished_at, (SELECT MIN(started_at) {shards}) "
                      f"{shards} ORDER BY finished_at DESC", (repo,))


def _audit_checks(db, repo, moments):
    from . import gate
    db.create_function("ran_to_end", 1, gate.ran_to_end)
    indexes = _indexes(db)
    if not {"checks_split_times", "checks_run_id"} <= indexes:
        # Before the first writer upgrades history, group the project in one pass.
        project = "checks WHERE run_id IN (SELECT run_id FROM runs WHERE repo=?)"
        first, last = db.execute(f"SELECT MIN(started_at), MAX(finished_at) FROM {project} "
                                 f"AND {_TIMED_SHARDS}", (repo,)).fetchone()
        if first is None:
            return None
        moments.extend((first, last))
        best = _whole_split(db, project, repo)
    else:
        best, seen = None, set()
        for run, finished, first in _split_candidates(db, repo, indexes):
            if not seen:
                moments.extend((first, finished))
            # A partial can finish after the best whole split in its run. Other runs
            # can still win until even their latest check finishes strictly earlier.
            if best and finished < best[0]:
                break
            if run in seen:
                continue
            seen.add(run)
            candidate = _whole_split(db, "checks INDEXED BY checks_run_id WHERE run_id=?", run)
            if candidate and (not best or candidate > best):
                best = candidate
    return median(end - start for start, end in best[2]) if best else None


class _RoundAudit(tuple):
    """(stops, past) carrying whether existing history was read cleanly."""

    def __new__(cls, stops, past, complete):
        audit = super().__new__(cls, (stops, past))
        audit.complete = complete
        return audit


def round_audit(repo, since, current=None):
    """Recent landing stops and past failures with their changed files.
    Count a run once per test, using the narrowest check that named it. A check stopped
    for silence can name its whole set. Only the file evidence ages out after 2,000 runs.
    """
    stops, past, files = {}, [], {}
    try:
        os.lstat(path())
    except FileNotFoundError:
        return _RoundAudit(stops, past, True)
    except OSError:
        return _RoundAudit(stops, past, False)
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            # A single check can name hundreds of tests. Fetch the file list after
            # grouping so SQLite needn't spool it with every row it sorts. LIMIT
            # lets the two readers of reds share one scan of the history.
            rows = db.execute("""
                WITH reds AS (
                    SELECT t.*, task_files IS NOT NULL AS has_files
                    FROM test_reds t CROSS JOIN runs USING (run_id)
                    WHERE repo=? AND run_id IS NOT ? AND flaky=0 AND t.kind IN ('landing','chosen')
                    LIMIT -1 OFFSET 0
                ), latest AS (
                    SELECT run_id FROM reds WHERE has_files GROUP BY run_id
                    ORDER BY MAX(at) DESC, run_id DESC LIMIT 2000
                ), checks AS (
                    SELECT reds.*, latest.run_id IS NOT NULL AS recent,
                           COUNT(*) OVER (PARTITION BY run_id, round, kind, tree, at) AS named
                    FROM reds LEFT JOIN latest USING (run_id)
                    WHERE latest.run_id IS NOT NULL OR (kind='landing' AND at>=?)
                )
                SELECT run_id, test, MAX(kind='landing' AND at>=?), MIN(named),
                       CASE WHEN recent THEN (SELECT task_files FROM runs WHERE run_id=checks.run_id) END
                FROM checks GROUP BY run_id, test
            """, (repo, current, since, since))
            for run, test, stopped, named, raw in rows:
                if stopped:
                    stops.setdefault(test, set()).add(run)
                if not raw:
                    continue
                if run not in files:
                    # runs.run_id is a primary key, so one immutable set serves every test in a run.
                    try:
                        decoded = json.loads(raw)
                    except (ValueError, TypeError, RecursionError):
                        decoded = None
                    files[run] = (frozenset(decoded)
                                  if isinstance(decoded, list) and all(isinstance(p, str) for p in decoded)
                                  else None)
                if (paths := files[run]) is not None:
                    past.append((run, test, paths, named))
    except (OSError, sqlite3.Error, UnicodeEncodeError):
        return _RoundAudit(stops, past, False)
    return _RoundAudit(stops, past, True)


def recent_test_reds(repo, since, until, current=None):
    """Test names in `test_reds` for other runs of `repo` within `[since, until]`.
    Empty where no history exists yet; None when reading existing history fails.
    """
    if repo is None:
        return set()
    if (not isinstance(repo, str)
            or isinstance(since, bool) or isinstance(until, bool)
            or not isinstance(since, (int, float)) or not isinstance(until, (int, float))
            or not (math.isfinite(since) and math.isfinite(until))):
        return None
    if since > until:
        return set()
    try:
        os.lstat(path())
    except FileNotFoundError:
        return set()
    except OSError:
        return None
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            # Correlated EXISTS scans test_reds once and probes runs by primary key,
            # avoiding nested scans or Bloom filters over runs with stale statistics.
            return {row[0] for row in db.execute(
                "SELECT DISTINCT t.test FROM test_reds t "
                "WHERE typeof(t.at) IN ('integer', 'real') AND t.at >= ? AND t.at <= ? "
                "AND t.run_id IS NOT ? AND typeof(t.test) = 'text' "
                "AND EXISTS (SELECT 1 FROM runs WHERE run_id = t.run_id AND repo = ?)",
                (since, until, current, repo))}
    except (OSError, sqlite3.Error, UnicodeEncodeError):
        return None


def suite_reds(line, run, failed_at):
    """The tests the whole suite of `line`'s target that failed `run`'s merge at `failed_at`
    (`behind.failed`) left failing; none where it named none or history cannot say.  That date
    picks the check, as one stopped since has finished too, and one killed has no outcome either;
    its start leaves out what an earlier go on the same tip named."""
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            return [test for test, in db.execute(
                "SELECT DISTINCT t.test FROM test_reds t JOIN ("
                "SELECT run_id, head_sha, started_at FROM landing_decisions "
                "WHERE line=?1 AND decision='behind' AND finished_at<=?3 "
                "AND EXISTS (SELECT 1 FROM json_each(members) WHERE value=?2) "
                "ORDER BY rowid DESC LIMIT 1) d ON t.run_id=d.run_id AND t.tree=d.head_sha "
                "AND t.at BETWEEN d.started_at AND ?3 "
                "WHERE t.kind='tip' AND t.flaky=0 ORDER BY t.test", (line, run, failed_at))]
    except (OSError, sqlite3.Error):
        return []


def test_audit(repo):
    """Per-file outcomes, the median seconds of a piece of the latest landing check that ran the
    suite whole, and the span in days of retained repo rows. Whole is every one of its more than one
    pieces run to its end as first run on one tree (`gate.ran_to_end`): a piece run again and a
    narrowing's tests take seconds, and the pieces of every row retained, mostly a week older
    and cut finer, read a fifth of what a landing's took (17 Nov 2026)."""
    reds, budget, moments = {}, None, []
    try:
        with contextlib.closing(_connect(readonly=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN")     # one snapshot for test_reds and its landing runs
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "test_reds" in tables:
                # With stale statistics, starting from runs can rescan every red per run.
                _, _, runs = _check_tables(connection)
                reds = {row["test"]: dict(row) for row in connection.execute(
                    "SELECT test, SUM(CASE WHEN flaky=1 THEN 1 ELSE 0 END) AS flakes, "
                    "COUNT(DISTINCT CASE WHEN flaky=0 AND t.kind IN "
                    "('done-when','chosen','rules','landing') THEN t.run_id END) AS catches, "
                    "COUNT(DISTINCT CASE WHEN flaky=0 AND t.kind='tip' THEN t.run_id END) "
                    "AS main_red, MIN(CASE WHEN typeof(at) IN ('integer','real') AND abs(at)<9e999 "
                    "THEN at END) AS first, MAX(CASE WHEN typeof(at) IN ('integer','real') "
                    "AND abs(at)<9e999 THEN at END) AS last "
                    f"FROM test_reds t CROSS JOIN {runs} USING (run_id) WHERE runs.repo=? GROUP BY test",
                    (repo,))}
            if "checks" in tables:
                budget = _audit_checks(connection, repo, moments)
    except (OSError, sqlite3.Error, UnicodeEncodeError):
        pass
    moments += [at for row in reds.values() for at in (row["first"], row["last"])
                if at is not None]
    days = (max(moments) - min(moments)) / 86400 if moments else 0
    return reds, budget, days


def _indexes(db):
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}


def _indexed(table, name, indexes):
    # Old statistics can favor a scan. A reader can also precede the first
    # write that installs the indexes.
    return f"{table} INDEXED BY {name}" if name in indexes else table


def _check_tables(db):
    indexes = _indexes(db)
    return (_indexed("checks", "checks_run_id", indexes),
            _indexed("checks", "checks_repository_id", indexes),
            _indexed("runs", "sqlite_autoindex_runs_1", indexes))    # run_id primary key


def suite_pace(project, suite, pieces):
    """Median seconds by machine for one of `pieces` and for preparing the tree once.
    Only whole green splits count. A missing sibling could be a piece still running, leaving
    only the fastest in the sample. Three observations let the median discard an outlier.
    Look back at most 100 runs of this project as REAL_WORK opens each run's record."""
    splits, times, preparations = {}, {}, {}
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            by_run, by_project, runs = _check_tables(db)
            for attempt, command, place, took, prep in db.execute(
                    f"WITH recent AS (SELECT DISTINCT run_id FROM {by_project} WHERE repository_id=?1 "
                    "ORDER BY rowid DESC LIMIT 100) "
                    "SELECT split_id, command, place, finished_at-started_at, prepare_seconds "
                    f"FROM {by_run} WHERE repository_id=?1 AND split_id IS NOT NULL AND run_id IN "
                    f"(SELECT run_id FROM recent CROSS JOIN {runs} USING (run_id) WHERE {REAL_WORK}) "
                    "AND kind IN ('landing','tip','done-when') AND exit=0 AND rerun=0 AND narrow=0 "
                    "AND typeof(started_at) IN ('integer','real') AND finished_at>started_at "
                    "AND typeof(finished_at) IN ('integer','real') AND command GLOB 'AK_SHARD=*' "
                    "AND substr(command, instr(command, ' ')+1)=?2 ORDER BY rowid", (project, suite)):
                share = re.match(r"AK_SHARD=([1-9][0-9]*)/([1-9][0-9]*) ", command)
                if not share or not place:
                    continue
                index, count = map(int, share.groups())
                seconds = took * count / pieces
                if index <= count and count > 1 and 0 < seconds < math.inf:
                    split = splits.setdefault((attempt, count), {})
                    split[index] = place, seconds, prep
    except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
        return {}, {}
    for (_, count), split in splits.items():
        if len(split) == count:
            for place, seconds, prep in split.values():
                times.setdefault(place, []).append(seconds)
                if isinstance(prep, (int, float)) and math.isfinite(prep) and prep >= 0:
                    preparations.setdefault(place, []).append(prep)

    def measured(samples):
        return {name: median(values) for name, values in samples.items() if len(values) >= 3}
    return measured(times), measured(preparations)


def _landings(db, scope=""):
    by_run, _, _ = _check_tables(db)
    return (f"FROM {by_run} WHERE kind IN ('landing','tip') AND run_id IN "
            f"(SELECT run_id FROM runs WHERE repo=:repo AND finished_at IS NOT NULL{scope})")


def has_landing_check(repo):
    """Whether a finished run of `repo` has even one landing check, before its merge or behind it."""
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            return bool(db.execute(f"SELECT 1 {_landings(db)} LIMIT 1", {"repo": repo}).fetchone())
    except (OSError, sqlite3.Error, UnicodeEncodeError):
        return False


def landing_checks(repo, suite=None):
    """`(run, tree, command, exit)` of each landing check under a finished run of the repository
    named `repo`: a run going may be between a red and its re-run, and its suite's times are kept
    only as its whole list ends (`gate.run_done_when`).  `suite`, a checkout's key
    (`suite_repository`), leaves out the runs of every other checkout of that name: a run keeping
    no key is this one's only while no run of the name, finished or going, keeps another."""
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            # a history no run was written to since runs keep the key knows no other
            keyed = suite is not None and "suite_repository_id" in {
                row[1] for row in db.execute("PRAGMA table_info(runs)")}
            scope = (" AND (suite_repository_id=:suite OR suite_repository_id IS NULL AND NOT EXISTS "
                     "(SELECT 1 FROM runs WHERE repo=:repo AND suite_repository_id<>:suite))"
                     if keyed else "")
            return db.execute(f"SELECT run_id, tree, command, exit {_landings(db, scope)}",
                              {"repo": repo, "suite": suite}).fetchall()
    except (OSError, sqlite3.Error, UnicodeEncodeError):
        return []


@contextlib.contextmanager
def conflicts(run_id, how, target, tip, *, log=None):
    """One row per file handed to a conflict fixer; its outcome ends with the fixer rounds.

    NULL means those rounds have not ended. A run with no history row keeps none here.
    """
    rows, ended = [], []

    def record(files):
        at = time.time()

        def insert(connection):
            added = []
            for path, added_only in files:
                cursor = connection.execute(
                    "INSERT INTO conflicts (run_id, at, how, target, tip, path, added_only) "
                    "SELECT run_id, ?, ?, ?, ?, ?, ? FROM runs WHERE run_id=?",
                    (at, how, target, tip, path, added_only, run_id))
                if cursor.rowcount:
                    added.append(cursor.lastrowid)
            return added

        if files:
            rows.extend(_write(insert, log) or [])
    try:
        yield record, ended
    finally:
        if rows:
            outcome = "resolved" if ended and ended[0] else "aborted"
            _write(lambda connection: connection.executemany(
                "UPDATE conflicts SET outcome=? WHERE rowid=?",
                [(outcome, row) for row in rows]), log)


phase = waiter.phase


def phases(run_id):
    """A run's phases in order, each `{phase, started_at, ended_at}`, the one under way ending
    at its last checkpoint; none for a run with no row."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            connection.row_factory = sqlite3.Row
            try:
                return [dict(row) for row in connection.execute(
                    "SELECT phase, started_at, ended_at FROM phases WHERE run_id=? "
                    "ORDER BY started_at, phase", (run_id,))]
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def add_turn_tokens(run_id, role, paths, *, harness=None, log=None):
    """Count reported turns once, whether their finally block or their run's ending gets here."""
    _write(lambda connection: _add_turn_tokens(connection, run_id, role, paths, harness), log)


# Statistics from a single run can otherwise put a table scan under the writer lock.
_RUN_USAGE = "turn_usage INDEXED BY turn_usage_run_id"
_RUN_TOKENS = f"SELECT SUM(input + cache_write + cache_read + output) FROM {_RUN_USAGE} WHERE run_id=?"


def _add_turn_tokens(connection, run_id, role, paths, harness):
    from .harness import load as harness_plugin
    column = "executor_tokens" if role == "executor" else "reviewer_tokens" \
        if role == "reviewer" else None
    if column is None:
        return
    row = connection.execute("SELECT counted_turns FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        return
    counted = set(json.loads(row[0] or "[]"))
    plugin = harness_plugin(harness)
    values = []

    def held():
        return connection.execute(_RUN_TOKENS, (run_id,)).fetchone()[0] or 0
    with plugin.token_replay():
        for out in paths:
            out = Path(out)
            turn = str(out.resolve())
            if turn not in counted and not _in_a_later_one(connection, plugin, run_id, out, counted):
                before = held()
                usages = _turn_usage(connection, plugin, run_id, out)
                # its own counts first: a harness's total holds a resumed session's earlier turns
                # again, or leaves its helpers out, and a killed turn has none.  Counted after the
                # turn that resumed it, it adds no share that one's row just gave back
                value = (sum(sum(usage[4:8]) for usage in usages) + held() - before if usages
                         else plugin.tokens(out))
                if value is not None:
                    values.append(value)
                    counted.add(turn)
                    # kept at once, so a later turn of the same session among `paths` sees them
                    connection.executemany(
                        "INSERT INTO turn_usage (turn, run_id, role, account, model, began, at, "
                        "input, cache_write, cache_read, output, machine) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        [(turn, run_id, role, *usage) for usage in usages])
    if not values:
        return
    # The total, its rows by model and the turns they include survive or roll back together,
    # even after a kill.
    connection.execute(
        f"UPDATE runs SET {column}=COALESCE({column},0)+?, counted_turns=? WHERE run_id=?",
        (int(sum(values)), json.dumps(sorted(counted)), run_id))


def _in_a_later_one(connection, plugin, run_id, out, counted):
    """A later turn kept before rollout counts were available may include this one's share."""
    uncounted = 0
    for later, spent in plugin.later_turn_counts(
            out, lambda turns: _recorded_usage(connection, run_id, turns)):
        turn = str(later.resolve())
        if turn not in counted:
            if spent is not None:
                uncounted += spent
            continue
        kept, = connection.execute(_RUN_TOKENS + " AND turn=?", (run_id, turn)).fetchone()
        # A counted turn predating per-model rows also predates rollout recovery.
        if kept is None:
            return True
        if spent is None:
            continue
        excess = kept - spent
        # Only excess beyond intervening uncounted turns could have absorbed this turn.
        if excess > uncounted:
            return True
        if excess > 0:
            uncounted -= excess
    return False


def _recorded_usage(connection, run_id, turns):
    """Per-type tokens already kept in this run for any of `turns`."""
    wanted = {str(Path(one).resolve()) for one in turns}
    if not wanted:
        return (0, 0, 0, 0)
    total = [0, 0, 0, 0]
    for turn, *numbers in connection.execute(
            "SELECT turn, input, cache_write, cache_read, output "
            f"FROM {_RUN_USAGE} WHERE run_id=?", (run_id,)):
        if turn in wanted:
            for kind, number in enumerate(numbers):
                total[kind] += number or 0
    return tuple(total)


def _turn_usage(connection, plugin, run_id, out):
    """(account, model, began, at, input, cache write, cache read, output, machine)
    for each model the turn in `out` reported, as `TURN_USAGE_SCHEMA` keeps them.

    It began when its `harness` receipt was written and ended at `turn_end`.  A killed turn of
    its session is taken by the rows kept for it, not by what it reports now, which a transcript
    coming home later changes.  Turns are counted in whatever order their collectors find them,
    so the session's later totals kept already, which may have taken its share, are counted again.
    """
    reported = plugin.replay_turn_usage(
        out, lambda turns: _recorded_usage(connection, run_id, turns))
    if reported is None:
        return []
    session, own, counts = reported
    began = _moment(out / "harness")
    if session is not None and began is not None:
        kept = {}
        for when, turn, model, *numbers in connection.execute(
                "SELECT began, turn, model, input, cache_write, cache_read, output "
                f"FROM {_RUN_USAGE} WHERE run_id=? AND began IS NOT NULL", (run_id,)):
            kept.setdefault((when, turn), {})[model] = tuple(numbers)
        this = began, str(out.resolve())
        turns = {this: (own, counts)}
        for one, rows in kept.items():
            if (found := plugin.turn_usage(Path(one[1]))) and found[0] == session:
                turns[one] = found[1], found[2] if found[1] else rows
        counts = _grown(turns, this)
        connection.executemany(
            f"UPDATE {_RUN_USAGE} SET input=?, cache_write=?, cache_read=?, output=? "
            "WHERE run_id=? AND turn=? AND model IS ?",
            [(*numbers, run_id, later[1], model) for later in turns if later > this and turns[later][0]
             for model, numbers in _grown(turns, later).items()])
    try:
        account = (out / "account").read_text()
    except OSError:
        account = None
    machine = _turn_machine(run_id, out)
    at = turn_end(out)
    return [(account, model, began, at, *numbers, machine)
            for model, numbers in counts.items()]


def _turn_key(run_dir, out_dir):
    """`out_dir` relative to `run_dir` (POSIX), else its resolved path: survives a copy of
    `.agentkit` onto different backing storage."""
    resolved = Path(out_dir).resolve()
    try:
        return resolved.relative_to(Path(run_dir).resolve()).as_posix()
    except ValueError:
        return str(resolved)


def note_turn_machine(run_dir, out_dir, machine=None):
    """Record which machine `out_dir` is launching on in `run_dir`'s `TURN_MACHINES` folder,
    returning that folder path (or None on error) so `box.command` can hide it read-only.
    `machine` is the listed name on another machine, else this host's own name (`readings.py`).
    Appended per launch so a turn turned away by a machine records this host when it runs here,
    and a killed turn keeps its own."""
    try:
        who = (machine or "").strip() or socket.gethostname()
    except OSError:
        who = None
    folder = Path(run_dir) / TURN_MACHINES
    line = ("\n" + json.dumps({"turn": _turn_key(run_dir, out_dir), "machine": who}) + "\n").encode()
    with contextlib.suppress(OSError):
        folder.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(folder / "log.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
        return folder
    return None


def _turn_machine(run_id, out):
    """The last machine recorded for `out` in its run's directory, or None."""
    run_dir = config.RUNS / str(run_id)
    want = _turn_key(run_dir, out)
    found = None
    with contextlib.suppress(OSError):
        with (run_dir / TURN_MACHINES / "log.jsonl").open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("turn") == want:
                    value = row.get("machine")
                    found = value if isinstance(value, str) and value else None
    return found


def _grown(turns, this):
    """What the turn `this` spent itself, by model, of a session's `turns`: {(began, turn): (its
    own usage where its counts total the session, else False; its counts)}.

    A total goes less the latest one before it that it holds, and less each turn killed since that
    it holds.  A harness's can leave out a turn killed after its result but before it was saved, and,
    since late December 2026, one killed without a result: taking off one it leaves out cuts into
    the turn's own usage, unless the turn's subagents used as much.
    """
    own, counts = turns[this]
    if not own:
        return counts

    def without(spent):
        rest = _less(counts, spent)
        if all(left >= used for left, used in zip(map(sum, zip(*rest.values())), own)):
            return rest
    killed = []
    for one in sorted((one for one in turns if one < this), reverse=True):
        total, spent = turns[one]
        if not total:
            killed.append(spent)
        elif rest := without(spent):
            counts = rest
            break
    for spent in killed:
        counts = without(spent) or counts
    return counts


def _less(counts, off):
    """`counts` by model less `off` by model, never below 0: each model's off its own count, and
    what that cannot hold off the others in turn, as a session's totals hold all its turns even
    where they name only the model of its latest."""
    left = {model: list(numbers) for model, numbers in counts.items()}
    for model, numbers in off.items():
        for kind, number in enumerate(numbers):
            for one in sorted(left, key=lambda name: name != model):    # its own model first
                taken = min(number, left[one][kind])
                left[one][kind] -= taken
                number -= taken
    return {model: tuple(numbers) for model, numbers in left.items()}


def turn_end(out):
    """The box reports on exit, even after long silence. A hard kill can leave only the
    empty report and the directory's timestamp from cleaning up the box."""
    from . import box
    event = _moment(out / "events.jsonl")
    with contextlib.suppress(OSError):
        report = (out / box.PROCESSES).stat()
        return max(event or 0, report.st_mtime if report.st_size else out.stat().st_mtime)
    return event


def _moment(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def record_review(run_id, review_id, *, harness, model, blocking, followup, note, round, verdict,
                  effort=None, approved_at=None, reviewed_head_sha=None, records=(), log=None):
    """Keep one finished review's weighed counts, its round, the round's verdict (the review's,
    after ak's overrides), the effort it ran at, the commit it reviewed and when it was approved,
    including landing reviews in the same round, and a `findings` row for each of `records` but
    its closing (`FINDINGS_SCHEMA`).

    Its output directory identifies it, so recording it again cannot count it twice; only
    runs already recorded in history can contribute.  At most one dispute row per finding in a
    review carries `outcome`, so additional accepted proofs for the same finding keep their own
    rows without double-counting the issue.
    """
    def insert(connection):
        if connection.execute(
                "INSERT INTO reviews (run_id, review_id, harness, model, blocking, followup, note, "
                "round, verdict, effort, approved_at, reviewed_head_sha) "
                "SELECT run_id, ?,?,?,?,?,?,?,?,?,?,? FROM runs WHERE run_id=? "
                "ON CONFLICT(run_id, review_id) DO NOTHING",
                (review_id, harness, model, blocking, followup, note, round, verdict, effort,
                 approved_at, reviewed_head_sha, run_id)).rowcount:
            at = time.time()
            # One dispute row per finding in a review carries `outcome`: an uphold beats a
            # concession/drop regardless of row order, so retry traversal order cannot flip
            # whether an upheld finding counts as taken back.
            kept = [dict(row) for row in records if row["kind"] not in (*hand_in.CLOSING, *hand_in.ANSWERS)]
            counted = []
            for row in sorted(kept, key=lambda row: row.get("outcome") in ("conceded", "dropped")):
                if row["kind"] == "dispute" and "finding" in row and isinstance(row.get("outcome"), str):
                    if row["finding"] in counted:
                        row["outcome"] = None
                    else:
                        counted.append(row["finding"])
            rows = [(run_id, review_id, round, *_finding(row), at) for row in kept]
            connection.executemany(
                "INSERT INTO findings (run_id, review_id, round, path, line, handed, kind, proof, "
                "commit_exit, base_exit, replayed, reason, outcome, inside_fix, finding_id, what, at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)

    _write(insert, log)


def finding_id(row):
    """Keep the original finding across replays without storing its proof output in history.
    The loop adds inside_fix only to history's copy, after handing the finding to the fixer."""
    if "finding_id" in row:
        return row["finding_id"]
    snapshot = {key: value for key, value in row.items() if key != "inside_fix"}
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def _finding(row):
    """A record's `findings` columns from `path` to `what`.  Its exit on base is its proof's
    `base` part, or the proof itself where ak ran it on base alone: a follow-up handed in from
    before the task (`before`) and proven with no base part (`prompts.weigh_review`), never one
    on a reviewed commit that is base's own.  A record whose kind weighing left alone was handed
    in as that kind."""
    evidence = row["evidence"]
    on_base = evidence.get("base") or (evidence if "before" in row and "commit" in evidence else {})
    target = row if row["kind"] == "finding" else row.get("finding")
    return (row["path"], row["line"], row.get("handed", row["kind"]), row["kind"],
            evidence.get("run", evidence.get("quote")),
            None if on_base is evidence else evidence.get("returncode"), on_base.get("returncode"),
            row.get("replayed"), row.get("conceded") or row.get("outside") or row.get("dropped"),
            row.get("outcome"), row.get("inside_fix"), finding_id(target) if target else None,
            row.get("what"))


def reviewed_runs(harness, model):
    """Of the runs the identity finished a review of, in whichever round and whatever became of
    the run since (its decision stood once given; a stopped run's never counts, `REAL_WORK`),
    per effort it reviewed at (None for a review from before efforts were recorded): how many,
    and how many it let through in round 1 (a round-1 review of its ended PASS).  A review from
    before its round was recorded counts for nothing."""
    _ensure_migrated()
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                counted = connection.execute(
                    "SELECT reviews.effort, COUNT(DISTINCT run_id), "
                    "COUNT(DISTINCT CASE WHEN reviews.round=1 AND reviews.verdict='PASS' "
                    "THEN run_id END) FROM reviews JOIN runs USING (run_id) "
                    f"WHERE harness=? AND model=? AND reviews.round IS NOT NULL AND {REAL_WORK} "
                    "GROUP BY reviews.effort", (harness, model))
                return {effort: (runs, let_through) for effort, runs, let_through in counted}
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return {}


def numbered_review(row):
    return type(row.get("round")) is int and row["round"] > 0


def _reviews_read():
    """({run_id: [dict(row), ...]}, {run_id: dict(row)}, {run_id: (findings, false)}) from one
    transaction of `reviews` and `findings`: each run's review rows in the order written, the
    first written of its lowest positive round, and its findings: each its reviews handed in and
    not ak's replay, that stood as one or made a note as its proof passed on the reviewed commit,
    and of them the false, those notes and each given up once disputed (`conceded` or `dropped`).
    Only old rows without finding ids keep their site-based count. Returns ({}, {}, {}) where
    the database cannot answer, and no findings where `findings` cannot be read."""
    _ensure_migrated()      # a reviews table from before rounds and efforts has neither column
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                connection.execute("BEGIN")     # one snapshot for reviews and findings
                connection.row_factory = sqlite3.Row
                by_run, first = {}, {}
                for values in connection.execute("SELECT * FROM reviews ORDER BY rowid"):
                    row = dict(values)
                    run_id = row["run_id"]
                    by_run.setdefault(run_id, []).append(row)
                    if numbered_review(row) and (
                            run_id not in first or row["round"] < first[run_id]["round"]):
                        first[run_id] = row
                try:
                    findings = {run: (found, false) for run, found, false in connection.execute(
                        "SELECT f.run_id, COUNT(*), SUM(f.kind = 'note' OR g.run_id IS NOT NULL) "
                        "FROM findings f LEFT JOIN (SELECT DISTINCT run_id, "
                        "COALESCE(finding_id, path || ':' || line) AS target "
                        "FROM findings WHERE kind = 'dispute' AND outcome IN ('conceded', "
                        "'dropped')) g ON g.run_id = f.run_id "
                        "AND g.target = COALESCE(f.finding_id, f.path || ':' || f.line) "
                        "WHERE f.handed = 'finding' AND f.replayed IS NULL "
                        "AND (f.kind = 'finding' OR f.kind = 'note' AND f.commit_exit = 0) "
                        "GROUP BY f.run_id")}
                except (OSError, sqlite3.Error, TypeError, ValueError):
                    findings = {}
                return by_run, first, findings
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return {}, {}, {}


def review_ends():
    """{(run_id, review_id): (left, at)}: how many faults each review left that block
    (`hand_in.Review.faults`), its replays' too, and when it ended.  A row from before `what`
    counts as one of its own, as does each where a read finds no such column: it adds none."""
    with _LOCK, contextlib.closing(_connect(readonly=True)) as connection:
        have = {row[1] for row in connection.execute("PRAGMA table_info(findings)")}
        what = "what" if "what" in have else "NULL"
        return {tuple(review): (left, at) for *review, left, at in connection.execute(
            "SELECT run_id, review_id, COUNT(DISTINCT CASE WHEN kind = 'finding' THEN "
            f"COALESCE(path || ':' || line || ':' || {what}, rowid) END), MAX(at) FROM findings "
            "GROUP BY run_id, review_id")}


def reviews():
    """{run_id: [dict(row), ...]}: every `reviews` row, in the order written; {} where the
    database cannot answer."""
    return _reviews_read()[0]


def broke_at_landing(row):
    """Whether the run recorded at least one landing break."""
    breaks = row.get("landing_breaks")
    return type(breaks) is int and breaks > 0


def merged(row, receipts=None):
    """Whether the run merged, including after its record is gone."""
    # Each is kept of a merged run alone, at a moment of its own, so any one can be all there is.
    if any(row.get(proof) is not None for proof in (
            "changed_lines", "merge_sha", "merge_observed_at", "live_at")):
        return True
    # Since flake tracking began, history_ending records breaks and flakes only on merge.
    # Older runs recorded breaks before merging.
    flakes = row.get("landing_flakes")
    if type(flakes) is int and flakes >= 0 and (flakes > 0 or broke_at_landing(row)):
        return True
    if receipts is not None and row["run_id"] in receipts:
        return receipts[row["run_id"]].merged
    return bool((record.saved(config.RUNS / row["run_id"]) or {}).get("merged"))


def parks(since, until):
    """The moments runs were parked in the inclusive range (legacy `parked_at` records);
    None where the database cannot answer. Stopped rows, which
    `REAL_WORK` leaves out of every other count: a park is a stop."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                return [row[0] for row in connection.execute(
                    "SELECT parked_at FROM runs WHERE parked_at >= ? AND parked_at <= ?",
                    (since, until))]
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def owner_time(kind, at, waited=None, *, session=None, log=None):
    """A moment of the owner's time: a question a seat `asked` them, a card `paged` to them, or
    a question `answered`, `waited` seconds after it was asked."""
    from . import notify

    def insert(connection):
        seat = notify.conversation_of(session) if session else None
        conversation = f"{seat[0].name}:{seat[3]}" if seat and seat[3] else None
        # where its harness cannot say the conversation now, its record still names the seat
        held = seat[1] if seat else config.session_records().get(session)
        connection.execute("INSERT INTO owner (at, kind, waited, conversation, seat) VALUES (?, ?, ?, ?, ?)",
                           (at, kind, waited, conversation, seat_key(held)))
    _write(insert, log)


def owner(since, until):
    """The moments of the owner's time in the inclusive range, `(at, kind, waited)` as
    `owner_time` wrote them; None where the database cannot answer."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                return connection.execute("SELECT at, kind, waited FROM owner WHERE at >= ? AND at <= ?",
                                          (since, until)).fetchall()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def last_done(conversation):
    """`(last, since, work)`: that conversation's last done, None before its first, since when
    dones are kept, and that done's `work`; None where the database cannot answer."""
    return _write(lambda connection: connection.execute(
        "SELECT (SELECT MAX(at) FROM dones WHERE conversation = ?), (SELECT since FROM kept), "
        "(SELECT work FROM dones WHERE conversation = ? ORDER BY at DESC LIMIT 1)",
        (conversation, conversation)).fetchone())


def seat_key(record):
    """The moment that seat's record was made, which no rename, new model or new conversation
    moves: what a done and the usage it took name their seat by.  None where it holds none."""
    from .harness import moment
    at = moment((record or {}).get("created"))
    return None if at is None else float(at)


def done(conversation, at, began, runs=(), *, work=None, seat=None, log=None):
    """A seat's done in that conversation, the owner's first message since its previous one, the
    runs the seat started in between, the seat's finished work and its `seat_key`.

    To read back the attempts, match `conversation` in `delivery_receipts(at, at)`.
    Two seats can finish at the same instant."""
    def insert(connection):
        connection.execute("INSERT INTO dones (conversation, at, began, work, seat) VALUES (?, ?, ?, ?, ?)",
                           (conversation, at, began, work, seat))
        connection.executemany("INSERT INTO done_runs (conversation, at, run_id) VALUES (?, ?, ?)",
                               [(conversation, at, run) for run in runs])
    _write(insert, log)


def done_check(session, at, gaps, *, checker, seconds, fingerprint, seat, asks_once=None):
    """A done check of seat `session` that ended `at`, finding `gaps` of its owner's asks not in
    the work, under the orchestrator and effort the record it leads to names then: read before
    the write waits for the history, so a switch meanwhile goes to the next check.  `seat` is
    the `seat_key` of the record it checked, `asks_once` whether what several models found
    missing from the same ask on counts as one of them."""
    try:
        record = config.resolved_record(session) or {}
    except config.Error:
        record = {}     # a chain of renames that cannot be followed names no orchestrator
    model = record.get("orchestrator") if isinstance(record.get("orchestrator"), str) else None
    effort = config.launched_effort(record, model, "orchestrator")
    release = config.current_model(model)
    name, harness, model_id, *counts = checker or (None,) * 7
    _write(lambda connection: connection.execute(
        "INSERT INTO done_checks (session, model, effort, orchestrator_harness, orchestrator_model, "
        "at, gaps, checker, checker_harness, checker_model, seconds, fingerprint, "
        "input, cache_write, cache_read, output, seat, asks_once) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session, model, effort, *release, at, gaps, name, harness, model_id, seconds, fingerprint,
         *counts, seat, asks_once)))


def dones(since, until):
    """The dones in the inclusive range as `(at, began, live, answered)`, from one snapshot.
    `live` is the last of its runs' moments verified live by `until` (`delivery_latency.PROVEN`)
    once every run has ended (`record.ENDED`) by `until`, at least one passed and every pass is
    verified.  Otherwise it is None, as in a history keeping no done runs, merges or probes.
    `answered` sums the answered waits of that conversation, and of its seat in any other, between
    began and done, zero with none, None before owner rows named conversations. None where the
    database cannot answer."""
    from . import delivery_latency
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                connection.execute("BEGIN")
                # a read connection makes no table: a history no write has met since done_runs
                # came still shows its dones, none of them known live, as does one keeping no
                # merges or probes
                proven = (connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'done_runs'").fetchone()
                          and delivery_latency.proven(connection))
                ended = ", ".join(f"'{state}'" for state in record.ENDED)
                # each attempt proven once, as the LIMIT keeps SQLite from copying `live` into both its uses
                lives = (f"SELECT conversation, at, CASE WHEN SUM(finished_at <= :now AND final_state IN ({ended}) "
                         "AND (final_state <> 'pass' OR live IS NOT NULL)) = COUNT(*) THEN MAX(live) END AS live "
                         f"FROM (SELECT conversation, at, final_state, finished_at, {proven} AS live "
                         "FROM done_runs LEFT JOIN runs AS attempts USING (run_id) "
                         "WHERE at BETWEEN :since AND :now LIMIT -1 OFFSET 0) GROUP BY conversation, at"
                         if proven else "SELECT NULL AS conversation, NULL AS at, NULL AS live")
                kept = {row[1] for row in connection.execute("PRAGMA table_info(owner)")}
                moved = " OR owner.seat = dones.seat" if _name_seats(connection, "owner", "dones") else ""
                answers = ("(SELECT COALESCE(SUM(waited), 0) FROM owner WHERE kind = 'answered' "
                           f"AND (owner.conversation = dones.conversation{moved}) "
                           "AND owner.at >= dones.began AND owner.at <= dones.at)"
                           if "conversation" in kept else "NULL")
                return connection.execute(f"SELECT at, began, live, {answers} FROM dones "
                                          f"LEFT JOIN ({lives}) USING (conversation, at) "
                                          "WHERE at BETWEEN :since AND :now",
                                          {"since": since, "now": until}).fetchall()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def _receipt_evidence(connection, since, until):
    def linked(table, fields):
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        rows = {}
        if "run_id" in columns:
            select = ", ".join(field if field in columns else "NULL" for field in fields)
            for values in connection.execute(
                    f"SELECT {select} FROM {table} WHERE run_id IN "
                    "(SELECT run_id FROM done_runs WHERE at BETWEEN ? AND ?)", (since, until)):
                row = dict(zip(fields, values))
                rows.setdefault(row["run_id"], []).append(row)
        return rows, columns

    turns, columns = linked("turn_usage", ("run_id", "turn", "role", "model",
                                           "input", "cache_write", "cache_read", "output"))
    reviews, _ = linked("reviews", ("run_id", "review_id", "harness", "model", "effort"))
    comparable = {"run_id", "turn", "role"} <= columns
    for run_id, records in reviews.items():
        paths = {row["turn"] for row in turns.get(run_id, ()) if row["role"] == "reviewer"}
        for review in records:
            path = review["review_id"]
            known = comparable and isinstance(path, str) and path.strip()
            review["usage_matched"] = path in paths if known else None
    return turns, reviews


def _name_seats(connection, *tables):
    """Whether rows of each of `tables` can name their seat: a read adds no column, and an upgrade
    cut short has added it to some tables alone."""
    return all(connection.execute("SELECT 1 FROM pragma_table_info(?) WHERE name = 'seat'",
                                  (name,)).fetchone() for name in tables)


def _seat_tokens(connection, since, until, table, counts, role="NULL"):
    """Each done in the range, by its conversation and time, with the sum of the `counts` its seat's
    rows of `role` in `table` report from its `began` to its `at`, if any does.  Nor is one there that
    began before the first done naming a seat, where such a row names none: it may be its own."""
    if not _name_seats(connection, "dones", table):
        return {}
    # a seat's final checks are its reviewing, not its own turns (`seat_tokens.checked`); rows from before
    # the column came are all its own
    columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    own = f" AND {'part.role' if 'role' in columns else 'NULL'} IS {role}"
    whole = ", ".join(f"CASE typeof({name}) WHEN 'integer' THEN {name} END" for name in counts.split())
    rows = f"{table} AS part ON part.at BETWEEN dones.began AND dones.at{own} AND part.seat"
    sums = {}       # made here, as one absurd count overflows SQLite's integers and fails every done
    for conversation, at, *reported in connection.execute(
            f"SELECT dones.conversation, dones.at, {whole} FROM dones JOIN {rows} = dones.seat "
            "WHERE dones.at BETWEEN ? AND ? AND (dones.began >= (SELECT MIN(at) FROM dones WHERE seat NOTNULL) "
            f"OR NOT EXISTS (SELECT 1 FROM (SELECT 1) JOIN {rows} IS NULL))", (since, until)):
        for count in (count for count in reported if count is not None):
            sums[conversation, at] = sums.get((conversation, at), 0) + count
    return sums


def delivery_receipts(since, until):
    """Each done in the inclusive range with its recorded attempts keyed by run ID.

    A receipt with a conversation and a measured start gets the last confirmation of
    its passes once every attempt has a known ending and every pass is live.
    Usage sums each role's reported run totals once, including failures. A reporting
    run can still lack turn reports. Each review's usage_matched compares its recorded
    path against that run's reviewer turns, or is None where comparison is unavailable.
    The orchestrator's and the checker's usage are the seat's own (`_seat_tokens`), the checker's twice:
    `turn_tokens` adds every turn of its checks filed since 28 December 2026, a check without a result too.
    None if the database cannot answer.
    """
    by_done = {}
    try:
        with contextlib.closing(_connect(readonly=True)) as connection:
            connection.execute("BEGIN")
            orchestrator = _seat_tokens(connection, since, until, "seat_usage", "tokens")
            checker = _seat_tokens(connection, since, until, "done_checks", "input cache_write cache_read output")
            checking = _seat_tokens(connection, since, until, "seat_usage", "tokens", "'reviewer'")
            rows = connection.execute(
                "SELECT conversation, began, at FROM dones "
                "WHERE at BETWEEN ? AND ? ORDER BY at",
                (since, until)).fetchall()
            if rows and connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'done_runs'").fetchone():
                turns, reviews = _receipt_evidence(connection, since, until)
                attempts = connection.execute(
                    "SELECT conversation, at, run_id, final_state, finished_at, change, "
                    "merge_sha, changed_lines, live_at, executor_tokens, reviewer_tokens "
                    "FROM done_runs LEFT JOIN runs USING (run_id) WHERE at BETWEEN ? AND ?", (since, until))
                for conversation, at, run_id, state, finished, change, sha, lines, live, build, review in attempts:
                    by_done.setdefault((conversation, at), {})[run_id] = {
                        "final_state": state, "finished_at": finished, "change": change or run_id,
                        "merge_sha": sha, "changed_lines": lines, "live_at": live,
                        "merged": bool(sha) or lines is not None or live is not None,
                        "executor_tokens": build, "reviewer_tokens": review,
                        "turn_usage": turns.get(run_id, []), "reviews": reviews.get(run_id, [])}
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None

    receipts = []
    for conversation, began, at in rows:
        runs = by_done.get((conversation, at), {})
        live = None
        if (conversation or "").strip() and began is not None and all(
                run["finished_at"] is not None and run["final_state"] in record.ENDED for run in runs.values()):
            passed = [run["live_at"] for run in runs.values() if run["final_state"] == "pass"]
            if passed and None not in passed:
                live = max(passed)
        usage = {"orchestrator": {"reported_tokens": orchestrator.get((conversation, at))},
                 "checker": {"reported_tokens": checker.get((conversation, at)),
                             "turn_tokens": checking.get((conversation, at))}}
        for role in ("executor", "reviewer"):
            values = [value for run in runs.values() if isinstance(value := run[f"{role}_tokens"], int)]
            usage[role] = {"reported_tokens": sum(values) if values else None,
                           "reporting_runs": len(values), "linked_runs": len(runs)}
        receipts.append({"conversation": conversation, "began": began, "at": at,
                         "runs": runs, "live_at": live, "usage": usage})
    return receipts


def rewrites(since, until):
    """Each real run that took a plan line live in the inclusive range,
    `(session, plan_line, live_at, rewritten)`: whether `ak plan check` replaced its check within
    `REWRITE_WINDOW` of its going live (`rewrote`).  None where the database cannot answer."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                # a read connection adds no column: a history no write has met since
                # check_rewritten_at came holds no stamp yet
                rewritten = ("check_rewritten_at IS NOT NULL"
                             if "check_rewritten_at" in {row[1] for row in
                                                         connection.execute("PRAGMA table_info(runs)")}
                             else "0")
                return connection.execute(
                    f"SELECT session, plan_line, live_at, {rewritten} FROM runs "
                    f"WHERE session IS NOT NULL AND plan_line IS NOT NULL "
                    f"AND live_at >= ? AND live_at <= ? AND {REAL_WORK}",
                    (since, until)).fetchall()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def open_step(run_id, step, at=None, *, log=None):
    """Count the step this process was in up to `at`, and count `step` from there."""
    at = time.time() if at is None else at
    close_step(run_id, at, log=log)
    if step in STEP_COLUMNS:
        entry = _OPEN[run_id] = [step, at, at]
        # the row ends where it begins until a checkpoint or the close moves its end: a loop
        # that dies before either leaves no endless row, and counts nothing, as its column; a
        # checkpoint that wrote first has moved `since`, and the end stays there
        _write(lambda connection: phase(connection, run_id, step, at, entry[1]), log)


def close_step(run_id, at=None, *, keep=False, log=None):
    """Add the seconds this process's step ran since it was last counted; the step, or None.

    Only the process running a step counts it, so nobody adds the time after a loop died,
    parked or was stopped: the sampler's checkpoint (`keep`, which counts and carries on)
    already counted the dead loop's work to within its interval.  A retry closes its step for
    the wait and opens it again after.  Its row ends where its column is counted to, never
    earlier: a wall clock stepped back counts nothing and moves no end back.
    """
    at = time.time() if at is None else at
    entry = _OPEN.get(run_id) if keep else _OPEN.pop(run_id, None)
    if entry is None:
        return None
    step, _, opened = entry

    def count(connection):
        # A checkpoint and the close can reach the writer in either order, so what is left to
        # count is read in its turn, and moves there once committed: a failed write leaves it.
        since = entry[1]
        end = max(since, at)
        with connection:
            add_seconds(run_id, step, end - since, connection=connection)
            phase(connection, run_id, step, opened, end)
        entry[1] = end

    _write(count, log)
    return step


ROLE_FIELDS = ("executor_effort", "executor_harness", "executor_model",
               "reviewer_effort", "reviewer_harness", "reviewer_model")
_UNSET = object()


def finish_run(run_id, *, final_state=None, verdict=None, rounds_used=None,
               finished_at=None, started_at=None, peak_rss_mb=None,
               executor=None, reviewer=None, session=None, repo=None, task_files=None,
               changed_lines=None, rules_bytes=None, own_orchestrator=None,
               own_orchestrator_effort=None, review_pair=None, landing_breaks=None,
               landing_flakes=None, saved=None, log=None,
               executor_effort=_UNSET, executor_harness=_UNSET, executor_model=_UNSET,
               reviewer_effort=_UNSET, reviewer_harness=_UNSET, reviewer_model=_UNSET):
    """Record the row's final lifecycle fields and duration in one commit.

    No reader sees an ending without the run time it closes.  `own_orchestrator` names the
    model whose seat wrote the pull request the run reviewed and `own_orchestrator_effort` the
    effort it was captured at (`run.pr_writer`), none for another's or a task.  `saved` is, for
    a row that never heard its run's ending (`transitions.history_agree`), the record's
    `(state, finished_at)` the ending was read from, `(None, None)` when its record is proven
    absent (`record.state_absent`): it is written only to a row still running whose disk state
    still matches, as a run started again since writes its own row.
    """
    finished_at = time.time() if finished_at is None else finished_at
    run_dir = config.RUNS / str(run_id)
    values = {"final_state": final_state, "verdict": verdict, "rounds_used": rounds_used,
              "finished_at": finished_at, "peak_rss_mb": peak_rss_mb,
              "executor": executor, "reviewer": reviewer, "session": session, "repo": repo,
              "task_files": task_files, "changed_lines": changed_lines,
              "rules_bytes": rules_bytes, "own_orchestrator": own_orchestrator,
              "own_orchestrator_effort": own_orchestrator_effort,
              "landing_breaks": landing_breaks, "landing_flakes": landing_flakes}
    values = {key: value for key, value in values.items() if value is not None}
    for key, value in (("executor_effort", executor_effort),
                       ("executor_harness", executor_harness),
                       ("executor_model", executor_model),
                       ("reviewer_effort", reviewer_effort),
                       ("reviewer_harness", reviewer_harness),
                       ("reviewer_model", reviewer_model)):
        if value is not _UNSET:
            values[key] = value
    peak = values.pop("peak_rss_mb", None)

    def publish(connection):
        if saved is not None:
            if saved == (None, None):
                unchanged = record.state_absent(run_dir, lock=lock)
            else:
                now = record.read_state(run_dir) or {}
                unchanged = (now.get("state"), now.get("finished_at")) == saved
            if not unchanged or not connection.execute(
                    "SELECT 1 FROM runs WHERE run_id=? AND final_state='running'",
                    (run_id,)).fetchone():
                return
        # A maintainer merge republishes the same ending: its pair, even NULL, belongs to
        # the config at that ending. A resume clears finished_at so its next ending records anew.
        connection.execute(
            "UPDATE runs SET review_pair=? WHERE run_id=? AND finished_at IS NOT ?",
            (review_pair, run_id, finished_at))
        _update(connection, run_id, values)
        if peak is not None:
            connection.execute(
                "UPDATE runs SET peak_rss_mb=MAX(COALESCE(peak_rss_mb,0), ?) WHERE run_id=?",
                (peak, run_id))
        if started_at is not None:
            # the earliest start stays: a loop restamps its record's start once it wins its
            # slot, and the wait for that slot is run time too
            connection.execute(
                "UPDATE runs SET started_at=COALESCE(MIN(started_at, ?), ?) WHERE run_id=?",
                (started_at, started_at, run_id))
        connection.execute(
            "UPDATE runs SET total_seconds=CASE WHEN started_at IS NULL THEN total_seconds "
            "ELSE MAX(0, ?-started_at) END WHERE run_id=?", (finished_at, run_id))
        if final_state == UNKNOWN:
            return  # Keep the recorded totals just as when the whole directory is gone.
        # Only launches with a harness receipt participate: old recorded totals stay as written.
        for receipt in sorted(run_dir.glob("round-*/*/harness")):
            # A count can overflow partway through its model rows. Keep the ending uncommitted
            # until all turns are tried, so an interrupted recovery still finds a running row.
            connection.execute("SAVEPOINT turn")
            try:
                out = receipt.parent
                role = "reviewer" if out.name.startswith("reviewer") else "executor"
                _add_turn_tokens(connection, run_id, role, [out], receipt.read_text().strip())
            except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError, config.Error):
                connection.execute("ROLLBACK TO turn")
            connection.execute("RELEASE turn")

    # A writer can hold the lock before its record appears. Recheck after it lets go.
    with contextlib.suppress(OSError):
        with (record.recovery_lock(run_dir) if saved is not None and run_dir.is_dir()
              else contextlib.nullcontext()) as lock:
            _write(publish, log)


def _rss_pids(pid):
    """The loop and all its descendants. A missing or stale list invalidates the whole walk."""
    def child_lists(parent):
        tasks = host.PROC / str(parent) / "task"
        tids = os.listdir(tasks)
        if str(parent) not in tids or not all(tid.isdigit() for tid in tids):
            raise ValueError
        return {tid: (tasks / tid / "children").read_bytes() for tid in tids}

    def task_children(parent):
        snapshots[parent] = child_lists(parent)
        for data in snapshots[parent].values():
            for word in data.split():
                if not word.isdigit() or not (child := int(word)):
                    raise ValueError
                yield child

    def walk(table=None):
        pids, todo = {pid}, [pid]
        while todo:
            parent = todo.pop()
            children = task_children(parent) if table is None else table.get(parent, ())
            for child in children:
                if child in pids:
                    continue
                if table is None:
                    # A child names the process leader even when another thread launched it.
                    stat = host.proc_stat(child, host.PROC)
                    if stat is None or stat.ppid != parent:
                        raise ValueError
                pids.add(child)
                todo.append(child)
        return pids

    snapshots = {}
    with contextlib.suppress(OSError, ValueError):
        pids = walk()
        # An exit can move a child to an earlier thread or ancestor. Recheck after the whole walk.
        if all(child_lists(parent) == lists for parent, lists in snapshots.items()):
            return pids

    table = {}
    for entry in os.listdir(host.PROC):
        if entry.isdigit() and (stat := host.proc_stat(entry, host.PROC)) is not None:
            table.setdefault(stat.ppid, []).append(int(entry))
    return walk(table)


def _start_reading(run_id, pid):
    """Startup maxima inputs and the matching local launch, if known.

    Admission takes a missing launch stamp for a start (`gate._shows_nothing_yet`); a measurement
    needs proof of one, read again after the memory so nothing it names changed meanwhile.
    """
    def starting():
        launched = (owner.run_dir / worker.LAUNCHED).lstat()
        if 0 <= time.time() - launched.st_mtime < gate.STARTING:
            return owner.stamp(launched)

    reading, launch = {}, None
    with contextlib.suppress(Exception):
        launch = launch_memory.snapshot()
    with contextlib.suppress(Exception):    # a lost measurement must not cost the RSS sample
        from . import gate, worker
        owner = launch_memory.identity(run_id, pid)
        if owner and (launched := starting()):
            mb, sampled_ns = owner.measure()
            if mb and starting() == launched:
                reading = {owner.step: mb, "boot": owner.boot}
                if launch and launch.matches(owner, launched):
                    return reading, launch, sampled_ns
    return reading, None, None


_IO_DEVICE = re.compile(r"(?:0|[1-9][0-9]*):(?:0|[1-9][0-9]*)").fullmatch
_IO_DECIMAL = re.compile(r"0|[1-9][0-9]*").fullmatch


def _run_unit(run_id, pid=None):
    """Usable unified cgroup path of `run_id`'s own unit for `pid`, or None."""
    if not isinstance(run_id, str) or not run_id:
        return None
    pid = os.getpid() if pid is None else pid
    if isinstance(pid, str) and re.fullmatch(r"[1-9][0-9]*", pid):
        pid = int(pid)
    if type(pid) is not int or pid <= 0:
        return None
    relative = host._usable_cgroup(host.process_cgroup(pid))
    unit = Path(relative) if relative else None
    if unit is None or not re.fullmatch(
            rf"agentkit-run-{re.escape(run_id)}(?:-[0-9]+)?\.(?:scope|service)", unit.name):
        return None
    return unit


def _unit_mb(run_id, pid):
    """MiB held by the unit of `run_id`'s own that its loop `pid` runs in, None without such a unit.

    The groups that loop runs checks in beside the runs' slice (`roundloop._QuickTests`) are left
    out: chosen tests wait for room of their own (`gate._piece_fits`), all but what an approved
    change starts with, once its reviewer has ended.  Counted here, they were most of what a run
    waited for: 1.7 and 6.3 GB in two projects, 0.4 and 2.9 without them (29 Dec 2026)."""
    unit = _run_unit(run_id, pid)
    return None if unit is None else host.held_mb(host.cgroup_path(str(unit)), swap=True)


def _parse_io_wbytes(text):
    """Per-device cumulative wbytes from cgroup v2 io.stat, skipping uncertain rows."""
    if not text:
        return {}
    devices, seen = {}, set()
    for line in text.split("\n"):
        parts = re.split(r"[ \t]+", line.strip(" \t"))
        device = parts[0]
        if not _IO_DEVICE(device):
            continue
        if device in seen:
            devices.pop(device, None)
            continue
        seen.add(device)
        wbytes = None
        for field in parts[1:]:
            key, sep, value = field.partition("=")
            if key != "wbytes":
                continue
            if not sep or wbytes is not None or not _IO_DECIMAL(value):
                wbytes = None
                break
            wbytes = value
        if wbytes is not None:
            devices[device] = wbytes
    return devices


def log_disk_writes(group, log):
    """Log a cgroup's cumulative per-device io.stat bytes written once, best-effort.

    Write counters measure traffic (including overwrites) as of this sample without waiting for
    later writeback; they do not measure free space consumed and never feed admission or cleanup.
    """
    if group is None or log is None:
        return
    with contextlib.suppress(Exception):
        text = None
        for fd in host._direct_group(group):
            text = host._read_cgroup_file(fd, "io.stat")
        writes = _parse_io_wbytes(text)
        if writes:
            pairs = " ".join(f"{device}={value}" for device, value in writes.items())
            getattr(log, "file_only", log)(
                f"disk writes ({group.name}, cumulative bytes written): {pairs}")


def sample_rss(run_id, pid=None, *, log=None):
    """Sample and retain the most the run holds, and the most its unit held while a worker was
    starting.

    Admission sets that peak against the memory a unit or the host has left, so it is counted as
    that is, by cgroup (`_unit_mb`).  Without a unit, the RSS of its loop's process tree stands in.
    That counts a page once for each process sharing it: on 29 December 2026 the runs at work held
    5.2 GB and their RSS came to 10.1, and runs waited in line for the difference."""
    pid = os.getpid() if pid is None else int(pid)
    try:
        if (mb := _unit_mb(run_id, pid)) is None:
            mb = sum(host.resident_bytes(current) or 0 for current in _rss_pids(pid)) / (1024 * 1024)
    except (OSError, ValueError, TypeError):
        return None
    reading, launch, sampled_ns = _start_reading(run_id, pid)
    values = {"mb": mb, "run_id": run_id, "boot": None, "executor": None, "reviewer": None, **reading}
    # Another boot's first reading replaces both maxima; no reading keeps them.
    starts = ", ".join(
        f"{role}_start_mb=CASE WHEN COALESCE(:boot, start_boot) IS start_boot "
        f"THEN MAX(COALESCE({role}_start_mb, :{role}), COALESCE(:{role}, {role}_start_mb)) "
        f"ELSE :{role} END" for role in ("executor", "reviewer"))

    def keep(connection):
        updated = connection.execute(
            f"UPDATE runs SET peak_rss_mb=MAX(COALESCE(peak_rss_mb,0), :mb), {starts}, "
            "start_boot=COALESCE(:boot, start_boot) WHERE run_id=:run_id", values)
        if launch and updated.rowcount:
            # SQLITE_FULL on the optional write can roll back the whole transaction.
            connection.commit()
            with contextlib.suppress(Exception):
                launch.keep(connection, reading[launch.identity.step], sampled_ns, time.time() - READINGS_KEPT_FOR)

    _write(keep, log)
    return mb


def _run_fields(row, omit=()):
    return {key: row[key] for key in row.keys() if key != "has_shards" and key not in omit}


@contextlib.contextmanager
def _checked_reader():
    """Share one connection, checking legacy token totals outside each read transaction.

    `query(db)` must fetch its results and may be retried on a new connection.
    """
    connection = opened = checked = None

    def close():
        nonlocal connection
        if connection is not None:
            connection.close()
            connection = None

    def identity():
        try:
            info = path().stat()
        except OSError as exc:
            if exc.errno != errno.ELOOP:
                return None
            # Like _connect, follow valid chains longer than stat's symlink limit.
            try:
                info = path().resolve().stat()
            except RuntimeError:
                return None
        return info.st_dev, info.st_ino

    def reader():
        nonlocal connection, opened
        before = identity()
        if connection is not None and before is not None and before == opened:
            return connection
        close()
        connection = _connect(readonly=True)
        # A standby restore can publish or withdraw the file during the open itself.
        if before is None or before != identity():
            raise OSError("history changed during open")
        opened = before
        connection.row_factory = sqlite3.Row
        return connection

    def read(query, *, unreadable=None):
        nonlocal checked
        attempts = {}
        retry = True
        while True:
            try:
                # In rollback mode even this short snapshot can block a local writer.
                with _LOCK, reader() as db:
                    db.execute("BEGIN")
                    snapshot = None
                    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                        # SQLite's data_version is comparable only on the same connection.
                        snapshot = db, db.execute("PRAGMA data_version").fetchone()[0]
                    try:
                        result = query(db)
                    except sqlite3.Error:
                        if snapshot is None or unreadable is None:
                            raise
                        # COMMIT can repeat SQLITE_CORRUPT and skip the recount of healthy rows.
                        db.rollback()
                        # Retry an interrupted scan without recounting permanent damage twice.
                        # The next pass checks both file identity and version again.
                        if snapshot == checked and retry:
                            retry = False
                            continue
                        result = unreadable
            except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
                close()
                if not retry:
                    return unreadable
                retry = False
                continue

            if snapshot is None or snapshot == checked:
                break
            # Allow one restored snapshot and one failed open on each. What a further
            # restore holds was never checked, so its counts can't be trusted.
            if snapshot not in attempts and len(attempts) == 2:
                return unreadable
            if attempts.get(snapshot) == 2:
                break
            attempts[snapshot] = attempts.get(snapshot, 0) + 1
            if _ensure_tokens_recounted():
                checked = snapshot
        return result

    try:
        yield read
    finally:
        close()


@contextlib.contextmanager
def run_reader():
    """Yield the lookup `get` makes, sharing one connection across rows."""
    with _checked_reader() as read:
        def lookup(run_id):
            row = read(lambda db: db.execute(
                "SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone())
            return _run_fields(row, MEASURES) if row else None

        yield lookup


def get(run_id):
    """Return one row as a plain mapping for machine-readable run status, but its `MEASURES`."""
    with run_reader() as lookup:
        return lookup(run_id)


def _utf8_ids(run_ids):
    return tuple(run for run in run_ids if isinstance(run, str)
                 and not any(0xD800 <= ord(ch) <= 0xDFFF for ch in run))


def _query_batches(ids, step, read):
    """Yield `(run_id, value)` from `read(batch)`, isolating any damaged row in a batch."""
    def walk(batch):
        seen = set()
        try:
            for item in read(batch):
                seen.add(item[0])
                yield item
        except sqlite3.DatabaseError as exc:
            # OperationalError (missing table/column) applies to the whole query, not one row.
            if type(exc) is not sqlite3.DatabaseError or len(batch) <= 1:
                return
            remaining = [run for run in batch if run not in seen]
            if len(remaining) == len(batch):
                mid = len(remaining) // 2
                yield from walk(remaining[:mid])
                yield from walk(remaining[mid:])
            elif remaining:
                yield from walk(remaining)

    for start in range(0, len(ids), step):
        yield from walk(ids[start:start + step])


def _task_files(db, run_ids):
    ids = _utf8_ids(run_ids)
    if not ids:
        return
    limit = db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
    # Read the stored bytes before SQLite can turn malformed UTF-16 into another path.
    encoding = db.execute("PRAGMA encoding").fetchone()[0]

    def read(batch):
        for run, raw in db.execute(
                "SELECT run_id, CAST(task_files AS BLOB) FROM runs "
                "WHERE typeof(task_files)='text' "
                f"AND run_id IN ({','.join('?' * len(batch))})", batch):
            try:
                paths = json.loads(raw.decode(encoding))
            except (ValueError, RecursionError):
                continue
            if isinstance(paths, list) and all(
                    isinstance(p, str) and p and "\0" not in p for p in paths):
                yield run, paths

    yield from _query_batches(ids, limit, read)


def task_files(run_ids):
    """Each available build-side path list for the selected runs."""
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            db.execute("BEGIN")  # One snapshot even when the selection needs several queries.
            yield from _task_files(db, run_ids)
    except (OSError, sqlite3.Error):
        return


def _proven_live(db, run_ids, now, *, exact_live=False):
    """Each selected run's `(merge_sha, proven_live_at)` from an open snapshot `db`.
    With `exact_live`, require the stored `runs.live_at` to equal the proven time."""
    from . import delivery_latency
    ids = _utf8_ids(run_ids)
    if not ids or not (live := delivery_latency.proven(db)):
        return
    # `:now` uses one variable slot, leaving `limit - 1` for run IDs per batch.
    step = max(1, db.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) - 1)
    match = " AND live_at = live" if exact_live else ""

    def read(batch):
        holders = ",".join(f":r{i}" for i in range(len(batch)))
        params = {f"r{i}": run for i, run in enumerate(batch)}
        params["now"] = now
        # LIMIT keeps SQLite from evaluating `live` twice; filtering `live IS NOT NULL`
        # keeps rows with undecodable `merge_sha` out of Python (PROVEN requires ASCII hex).
        for run, sha, at in db.execute(
                "SELECT run_id, merge_sha, live FROM ("
                f"SELECT attempts.run_id, attempts.merge_sha, attempts.live_at, {live} AS live "
                f"FROM runs AS attempts WHERE attempts.run_id IN ({holders}) LIMIT -1 OFFSET 0"
                f") WHERE live IS NOT NULL{match}", params):
            yield run, (sha, at)

    yield from _query_batches(ids, step, read)


def run_evidence(live_ids, file_ids=(), now=None, *, exact_live=False):
    """Read proven live `(merge_sha, time)` and build-side `task_files` in one read-only snapshot."""
    live_ids, file_ids = _utf8_ids(live_ids), _utf8_ids(file_ids)
    if not live_ids and not file_ids:
        return {}, {}
    live, files = {}, {}
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            db.execute("BEGIN")
            if live_ids:
                try:
                    for run, proof in _proven_live(
                            db, live_ids, time.time() if now is None else now,
                            exact_live=exact_live):
                        live[run] = proof
                except sqlite3.Error:
                    pass
            if file_ids:
                try:
                    for run, paths in _task_files(db, file_ids):
                        files[run] = paths
                except sqlite3.Error:
                    pass
    except (OSError, sqlite3.Error):
        pass
    return live, files


def _sqlite_number(value):
    return record.finite_number(value) and (not isinstance(value, int) or -2**63 <= value < 2**63)


def restore_live_at(receipts, *, now=None, log=None):
    """Restore missing `runs.live_at` once for expired passing deliveries with matching live proof.

    Reads only missing rows that already have a passing health check in one read-only query,
    compares each against its receipt in memory, and rechecks identity and proof in the
    conditional UPDATE so a changed row cannot inherit an earlier snapshot's proof.
    """
    from . import delivery_latency
    now = time.time() if now is None else now
    if not receipts or not _sqlite_number(now):
        return 0
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            if not (checks := delivery_latency.proven_checks(db, ("run_id", "repo"))):
                return 0
            encoding = db.execute("PRAGMA encoding").fetchone()[0]
            proof = delivery_latency.HEALTH_PROOF.format(checks=checks, run="attempts", limit=":now")
            # LIMIT keeps SQLite from evaluating the correlated MIN twice; NOT INDEXED avoids
            # random lookups through finished_runs_by_repo when scanning for rare missing live_at.
            rows = db.execute(
                "SELECT CAST(run_id AS BLOB), CAST(repo AS BLOB), finished_at, merge_sha, proven_at FROM ("
                "SELECT attempts.run_id, attempts.repo, attempts.finished_at, attempts.merge_sha, "
                f"(SELECT MIN(finished_at) FROM {proof}) AS proven_at "
                "FROM runs AS attempts NOT INDEXED "
                "WHERE attempts.live_at IS NULL AND attempts.final_state = 'pass' "
                "AND typeof(attempts.run_id) = 'text' "
                "AND typeof(attempts.repo) = 'text' AND attempts.repo <> '' "
                f"AND {delivery_latency.GIT_ID.format('attempts.merge_sha')} "
                "AND abs(attempts.started_at) < 9e999 "
                "AND attempts.started_at <= attempts.finished_at AND attempts.finished_at <= :now "
                "LIMIT -1 OFFSET 0"
                ") WHERE proven_at IS NOT NULL", {"now": now}).fetchall()
    except (OSError, sqlite3.Error):
        return 0
    repairs = []
    for raw_id, raw_repo, finished_at, merge_sha, proven_at in rows:
        try:
            run_id, repo_name = raw_id.decode(encoding), raw_repo.decode(encoding)
        except (AttributeError, UnicodeDecodeError):
            continue
        receipt = receipts.get(run_id)
        if not receipt:
            continue
        repo, want_finished, want_sha, live_at = receipt
        if (isinstance(repo, str) and repo and not sandbox(repo)
                and _repo_name(repo) == repo_name
                and isinstance(want_sha, str) and want_sha == merge_sha
                and _sqlite_number(want_finished) and want_finished == finished_at
                and _sqlite_number(live_at) and finished_at <= live_at <= now
                and proven_at <= live_at):
            repairs.append({"run_id": run_id, "repo": repo_name, "finished_at": finished_at,
                            "merge_sha": merge_sha, "live_at": live_at, "now": now})
    if not repairs:
        return 0

    def apply(connection):
        checks = _check_tables(connection)[0]
        proof = delivery_latency.HEALTH_PROOF.format(checks=checks, run="runs", limit=":live_at")
        sql = (
            "UPDATE runs SET live_at = :live_at "
            "WHERE run_id = :run_id AND typeof(run_id) = 'text' "
            "AND live_at IS NULL AND final_state = 'pass' "
            "AND typeof(repo) = 'text' AND repo = :repo "
            "AND finished_at = :finished_at AND merge_sha = :merge_sha "
            f"AND {delivery_latency.GIT_ID.format('merge_sha')} "
            "AND abs(started_at) < 9e999 AND started_at <= finished_at "
            "AND finished_at <= :live_at AND :live_at <= :now "
            f"AND EXISTS (SELECT 1 FROM {proof})"
        )
        return sum(connection.execute(sql, row).rowcount for row in repairs)

    return _write(apply, log) or 0


def running():
    """The ids of the rows still marked running, in insertion order; none if the database cannot answer."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                table = _indexed("runs", "running_runs", _indexes(connection))
                return [row[0] for row in connection.execute(
                    f"SELECT run_id FROM {table} WHERE final_state='running' ORDER BY rowid")]
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def _needs_migration(connection, *, writing=False):
    """Whether a database is behind the current schema.  One holding no ak table is for a write
    to set up and for a read to leave alone."""
    tables = {name for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not writing and not (tables & _AK_TABLES):
        return False
    indexes = _indexes(connection)
    if not (_SCHEMA_TABLES <= tables and _SCHEMA_INDEXES <= indexes
            and _shards_indexed(connection, indexes)):
        return True
    if (_date_only_peaks(connection)
            or connection.execute("PRAGMA user_version").fetchone()[0] < 3
            or not connection.execute("SELECT 1 FROM kept").fetchone()):
        return True
    dropped = set(DROPPED) if sqlite3.sqlite_version_info >= (3, 35) else set()
    for table, migrations in _TABLE_MIGRATIONS:
        have = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if any(name not in have for name, _ in migrations) or (table == "runs" and (dropped & have)):
            return True
    return False


def _ensure_migrated():
    """Bring an old database up to the current schema, best effort.

    Reads open read-only, so a database last written before the task-size columns
    existed would stay unreadable to them until some later write migrates it.  A
    database that cannot be migrated -- read-only, missing -- or one already at
    the current schema or holding no ak table is left alone, so reads never wait
    on the writer lock or touch a WAL, and fail soft as before.
    """
    try:
        if not path().exists():
            return
        with _LOCK, contextlib.closing(_connect(readonly=True)) as connection:
            if not _needs_migration(connection):
                return
        with _writing():
            _connect().close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        pass


def finished_repos():
    """Distinct repositories with at least one finished run, sorted by name."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                return [row[0] for row in connection.execute(
                    "SELECT DISTINCT repo FROM runs WHERE finished_at IS NOT NULL "
                    f"AND repo IS NOT NULL AND {REAL_WORK} ORDER BY repo")]
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def size_summary(repo, limit=SUMMARY_TASKS):
    """Median rounds for a repository's last finished tasks, overall and for big ones.

    Returns (overall, over_words, over_points): the median rounds_used over the runs,
    over those whose task was longer than SUMMARY_WORDS words outside the checks block,
    and over those with more than SUMMARY_POINTS numbered goal points.  Each is None
    where no finished run qualifies, and the whole answer is None where none finished.
    """
    name = _repo_name(repo)
    if name is None:
        return None
    _ensure_migrated()
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                rows = connection.execute(
                    "SELECT rounds_used, task_words, task_points FROM runs "
                    "WHERE repo=? AND finished_at IS NOT NULL AND rounds_used IS NOT NULL "
                    "AND (kind='task' OR kind IS NULL) "
                    f"AND {REAL_WORK} "
                    "ORDER BY finished_at DESC LIMIT ?", (name, limit)).fetchall()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None
    if not rows:
        return None
    over_words = [rounds for rounds, words, _ in rows
                  if record.finite_number(words) and words > SUMMARY_WORDS]
    over_points = [rounds for rounds, _, points in rows
                   if record.finite_number(points) and points > SUMMARY_POINTS]
    return (median([rounds for rounds, _, _ in rows]),
            median(over_words) if over_words else None,
            median(over_points) if over_points else None)


def rules_size(repo):
    """The bytes of `repo`'s AGENTS.md its last finished run was handed (`gitcall.rules_bytes` at
    its base, 0 where it was handed none), or None where no finished run recorded one."""
    name = _repo_name(repo)
    if name is None:
        return None
    _ensure_migrated()
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                row = connection.execute(
                    "SELECT rules_bytes FROM runs WHERE repo=? AND finished_at IS NOT NULL "
                    f"AND rules_bytes IS NOT NULL AND {REAL_WORK} "
                    "ORDER BY finished_at DESC LIMIT 1", (name,)).fetchone()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None
    return row[0] if row else None


def machine_name(name=None):
    """The machine name `turn_usage` and `checks` record: `name`, or this host's own."""
    return name or socket.gethostname()


def test_lengths(since, until):
    """What a test file takes on each machine, in seconds, by the name `checks` records, of the
    chosen tests asked for in `[since, until)`: where most files ran the median one, and on any
    other machine as much more or less as the files both ran took there, for each is handed
    different tests.  One that ran none of the same has no figure; a read error gives `{}`."""
    import zlib
    ran = {}
    try:
        with _LOCK, contextlib.closing(_connect(readonly=True)) as connection:
            # by the runs not over before it, whose checks an index finds: none finds them by time
            for who, repo, times in connection.execute(
                    "SELECT place, repo, selected_times FROM runs CROSS JOIN checks USING (run_id) "
                    "WHERE (runs.finished_at IS NULL OR runs.finished_at >= ?) "
                    "AND checks.kind = 'chosen' AND place <> '' AND selected_times IS NOT NULL "
                    "AND requested_at >= ? AND requested_at < ?", (since, since, until)):
                files = ran.setdefault(who, {})
                for name, seconds in json.loads(zlib.decompress(times)).items():
                    if seconds is not None:
                        files.setdefault((repo, name), []).append(seconds)
    except Exception:
        return {}
    took = {who: {one: median(got) for one, got in files.items()} for who, files in ran.items()}
    most = took[max(ran, key=lambda who: sum(map(len, ran[who].values())))] if ran else {}
    beside = {who: [seconds / most[one] for one, seconds in files.items() if most.get(one)]
              for who, files in took.items()}
    return {who: median(most.values()) * median(shares) for who, shares in beside.items() if shares}


def _runs_where(condition, values, suite=None):
    """Fetch matching rows, installing the caller's receipt filter on each connection."""
    def rows(db):
        if suite:
            db.create_function("suite_run", 2, suite)
        return [_run_fields(row) for row in db.execute(
            f"SELECT * FROM runs WHERE {condition}", values)]

    with _checked_reader() as read:
        return read(rows, unreadable=[])


def ended_runs(since, until, receipts=None):
    """Real runs with a finish date in the inclusive range, read as plain mappings."""
    def suite(run_id, repo):
        if run_id in receipts:
            return sandbox(repo) or receipts[run_id].sandbox
        return suite_run(run_id, repo)

    # CASE checks the dates first. With the repository index SQLite otherwise
    # opened every finished run's record in suite_run on each doctor probe.
    return _runs_where(f"CASE WHEN finished_at >= ? AND finished_at <= ? THEN {REAL_WORK} END",
                       (since, until), None if receipts is None else suite)


def changes_since(since):
    """Every run, whatever its state, of each change a run of which ended at or after `since`,
    read as plain mappings; none of a suite's (`suite_run`)."""
    change = "COALESCE(NULLIF(\"change\", ''), run_id)"
    return _runs_where(f"{change} IN (SELECT {change} FROM runs WHERE finished_at >= ?) "
                       "AND NOT suite_run(run_id, repo)", (since,))


def conflict_rows(since, until):
    """Real conflicts by date, plus earlier conflicts on changes merged in the range."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            connection.row_factory = sqlite3.Row
            try:
                return [dict(row) for row in connection.execute(
                    'SELECT c.at, c.path, c.added_only, repo, '
                    'COALESCE(NULLIF("change", \'\'), run_id) AS "change" '
                    'FROM conflicts c JOIN runs USING (run_id) WHERE c.at <= ? AND '
                    '(c.at >= ? OR (repo, COALESCE(NULLIF("change", \'\'), run_id)) IN ('
                    'SELECT repo, COALESCE(NULLIF("change", \'\'), run_id) FROM runs '
                    'WHERE finished_at >= ? AND finished_at <= ? AND changed_lines IS NOT NULL)) '
                    f'AND {REAL_WORK}', (until, since, since, until))]
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def findings(since, until):
    """Weighed rows of real runs by date, plus earlier follow-ups and answered disputes
    for merged changes' counts, with every column their table has (`inside_fix` only since it
    was added). Keep their run's change and whether an earlier blocking round raised the same
    path and proof, even before the inclusive range."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            connection.row_factory = sqlite3.Row
            try:
                connection.execute("BEGIN")     # both reads see one state of the table
                # All findings of one run belong together. Its receipt can change before
                # the next read, so keep its classification only on this connection.
                connection.create_function("suite_run", 2, functools.cache(suite_run))
                rows = [_run_fields(row) for row in connection.execute(
                    "SELECT f.*, runs.* FROM findings f JOIN runs USING (run_id) WHERE f.at <= ? "
                    "AND (f.at >= ? OR f.kind='follow-up' OR f.outcome IS NOT NULL) "
                    f"AND {REAL_WORK}", (until, since))]
                # The first blocking round to raise each row's path and proof in its run: one
                # pass over the table for all of them, where asking of each row apart was a pass
                # a row, minutes on a home with months of findings.
                asked = {(row["run_id"], row["path"], row["proof"]) for row in rows}
                first = {}
                for *key, round_ in asked and connection.execute(
                        "SELECT run_id, path, proof, round FROM findings WHERE kind='finding' AND "
                        "path IS NOT NULL AND proof IS NOT NULL AND round IS NOT NULL"):
                    key = tuple(key)
                    if key in asked and round_ < first.get(key, round_ + 1):
                        first[key] = round_
                for row in rows:
                    earlier = first.get((row["run_id"], row["path"], row["proof"]))
                    row["raised_again"] = int(
                        None not in (earlier, row["round"]) and earlier < row["round"])
                return rows
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def run_findings(run_id):
    """The run's `findings` rows in round order, as `record_review` wrote them; none for a run
    with no row or where the database cannot answer."""
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            connection.row_factory = sqlite3.Row
            try:
                table = _indexed("findings", "findings_run_round", _indexes(connection))
                rows = []
                for raw in connection.execute(
                        f"SELECT * FROM {table} WHERE run_id=? ORDER BY round, rowid", (run_id,)):
                    row = dict(raw)
                    for name, _ in FINDING_MIGRATIONS:
                        row.setdefault(name, None)
                    rows.append(row)
                return rows
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return []


def checks(since, until):
    """The board's columns of each check of a run ended in the inclusive range, unfinished checks
    included, in the order they were kept, each as it is read; none before checks were kept
    (30 Oct 2026).  The lock and connection last until the last row, or a failure, which reaches
    the caller once both are let go, so a caller sums the rows it has only once none failed."""
    with _LOCK, contextlib.closing(_connect(readonly=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")     # one snapshot for the rowids and the rows they name
        by_run, _, _ = _check_tables(connection)
        # Only rowids are sorted, and each row is read alone by its rowid: SQLite looks that up
        # whatever its statistics say, where in a join they can make it a scan of older checks.
        for (rowid,) in connection.execute(
                f"SELECT checks.rowid FROM runs CROSS JOIN {by_run} USING (run_id) "
                "WHERE runs.finished_at >= ? AND runs.finished_at <= ? ORDER BY checks.rowid",
                (since, until)):
            yield dict(connection.execute(
                "SELECT run_id, round, kind, tree, command, started_at, finished_at FROM checks "
                "WHERE rowid = ?", (rowid,)).fetchone())


def _checkout_path(repo):
    """Exact absolute checkout path from a run's saved `repo`, or None when unusable."""
    if not isinstance(repo, str) or "\0" in repo or not os.path.isabs(repo):
        return None
    base = os.path.basename(repo.rstrip(os.sep))
    if not base or base in (".", ".."):
        return None
    try:
        os.fsencode(repo)
    except UnicodeEncodeError:
        return None
    return repo


class PeakPrices(dict):
    """Optional `by_repo` retaining the same read's eligible runs for `forecast_inputs`."""

    def __init__(self):
        self.clear()

    def clear(self):
        super().clear()
        self.runs = {}
        self.k = 0
        self.since = self.until = None
        self.global_peak = None


def recent_peak_rss_mb(by_repo=None):
    """Median measured peak of real runs finished in the last seven days, or None.

    When `by_repo` is given, fill it with each exact absolute checkout path present in at least
    `k = max(4, ceil(sqrt(N)))` of those `N` receipts, mapped to the nearest-rank upper quartile
    (`ceil(3*k/4)`) of its latest `k` measured peaks ordered by `(finished_at, run_id)` descending.
    """
    if by_repo is not None:
        by_repo.clear()
    now = time.time()
    since = now - 7 * 86400
    saved = {} if by_repo is not None else None
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                # RUNS follows HOME. Resolve it once for this sample while holding the slot lock.
                connection.create_function(
                    "suite_run", 2, functools.partial(suite_run, saved=saved, runs=config.RUNS))
                # Date order favors the range index even with statistics from a tiny archive.
                # A reader before migration can still get the same prices without the index.
                rows = connection.execute(
                    "SELECT run_id, finished_at, peak_rss_mb FROM runs "
                    "WHERE finished_at BETWEEN ? AND ? AND peak_rss_mb > 0 AND CASE "
                    "WHEN typeof(finished_at) NOT IN ('integer', 'real') THEN 0 "
                    "WHEN typeof(peak_rss_mb) NOT IN ('integer', 'real') THEN 0 "
                    "WHEN peak_rss_mb >= ? THEN 0 "
                    f"WHEN {REAL_WORK} THEN 1 ELSE 0 END ORDER BY finished_at DESC",
                    (since, now, math.inf)).fetchall()
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None
    prices = by_repo if isinstance(by_repo, PeakPrices) else None
    peaks, by_checkout = [], {}
    for run_id, finished_at, peak in rows:
        if not (isinstance(peak, (int, float)) and math.isfinite(peak) and peak > 0):
            continue
        peaks.append(peak)
        if saved is not None and isinstance(run_id, str) and run_id:
            checkout = _checkout_path(saved.get(run_id))
            if checkout is not None:
                by_checkout.setdefault(checkout, []).append((finished_at, run_id, peak))
                if prices is not None:
                    prices.runs[run_id] = checkout, finished_at
    if not peaks:
        return None
    global_peak = median(peaks)
    if by_repo is not None:
        window = max(4, math.ceil(math.sqrt(len(peaks))))
        if prices is not None:
            prices.k, prices.since, prices.until = window, since, now
            prices.global_peak = global_peak
        rank = (3 * window - 1) // 4    # 0-based index for nearest-rank ceil(3*k/4)
        for checkout, samples in by_checkout.items():
            if len(samples) >= window:
                samples.sort(key=lambda item: (item[0], item[1]), reverse=True)
                by_repo[checkout] = sorted(peak for _, _, peak in samples[:window])[rank]
    return global_peak


def forecast_inputs(prices, wanted):
    """After releasing admission, read each wanted checkout's (starts, growth) in launch order.

    A checkout can have enough launches even when it has too few runs for a lifetime price.
    """
    def text(raw):
        # A decoding error would otherwise end the entire cursor before we can skip the row.
        try:
            return raw.decode()
        except UnicodeDecodeError:
            return None

    if not prices.runs or not wanted:
        return {}
    streams = {repo: ([], []) for repo in wanted}
    try:
        with contextlib.closing(_connect(readonly=True)) as db:
            db.text_factory = text
            for repo, first, mb in launch_memory.readings(db, prices.since, prices.until, prices.runs):
                if repo in streams:
                    starts, growth = streams[repo]
                    (starts if first else growth).append(mb)
    except (OSError, sqlite3.Error):
        return {}
    return streams


def peaks_so_far(run_ids, launch_peaks=None):
    """Each of those runs' peak so far by run id, as its sampler wrote it; none unmeasured."""
    sql = ("SELECT run_id, peak_rss_mb FROM runs WHERE peak_rss_mb IS NOT NULL "
           f"AND run_id IN ({', '.join('?' * len(run_ids))})")
    try:
        with _LOCK:
            connection = _connect(readonly=True)
            try:
                if launch_peaks is not None:
                    peaks = launch_memory.load_peaks(connection, sql, run_ids, launch_peaks)
                    if peaks is not None:
                        return peaks
                return dict(connection.execute(sql, run_ids))
            finally:
                connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return {}


def event_paths(run_dir, *, archive_group=None):
    """Logical worker event paths, including archives when given a retry grouping."""
    rounds = {}
    for out in Path(run_dir).glob("round-*/*"):
        path = out / "events.jsonl"
        try:
            number = int(out.parent.name.removeprefix("round-"))
            plain, packed = rounds.setdefault(number, ([], []))
            try:
                plain.append((path.stat().st_mtime_ns, str(path), path))
            except FileNotFoundError:
                if archive_group and (out / "events.jsonl.gz").is_file():
                    packed.append((_worker_stamp(out), str(path), path))
        except (OSError, ValueError):
            continue

    paths = []
    for number in sorted(rounds):
        plain, packed = rounds[number]
        if not plain or not packed:
            paths.extend(path for _, _, path in sorted(plain or packed))
            continue
        # A box exit can tie the next retry's last event. Compare exits only within
        # a group so an unrelated late report cannot move an archive ahead of it.
        pending = {}
        for item in sorted(packed, reverse=True):
            pending.setdefault(archive_group(item[2]), []).append(item)
        for at, name, path in sorted(plain):
            if waiting := pending.get(archive_group(path)):
                end = _worker_stamp(path.parent, at)
                while waiting and waiting[-1][:2] < (end, name):
                    paths.append(waiting.pop()[2])
            paths.append(path)
        paths.extend(path for _, _, path in sorted(item for group in pending.values() for item in group))
    return paths


def _worker_stamp(out, event=None):
    # Compression stamps both the archive and its directory. The box report survives
    # from exit, or failing that the harness receipt from launch.
    from . import box
    with contextlib.suppress(OSError):
        report = (out / box.PROCESSES).stat()
        if report.st_size:
            return report.st_mtime_ns
    if event is not None:
        return event
    with contextlib.suppress(OSError):
        return (out / "harness").stat().st_mtime_ns
    return 0


def event_tokens(path):
    """The reported count, or None if absent or unreadable."""
    with contextlib.suppress(*closed_stream.STREAM_ERRORS):
        return read_event_tokens(path)


def read_event_tokens(path, *, observe=None):
    """Prefer the harness's final usage over the messages it already includes.

    Without it each message counts once, at its last usage: a stream may carry one message as
    an event per content block, each repeating that message's id and usage. Let read errors
    propagate so callers can discard everything `observe` saw before a bad gzip footer.
    """
    from .harness import event_entries, starts_turn, zero_is_placeholder

    def count(value):
        if not isinstance(value, dict):
            return None
        numbers = {key: number for key, number in value.items()
                   if isinstance(number, (int, float)) and not isinstance(number, bool)
                   and math.isfinite(number) and number >= 0}
        for key in ("total_tokens", "tokens"):
            if key in numbers:
                return numbers[key]
        camel = {key.lower(): number for key, number in numbers.items()}
        if "inputtokens" in camel or "outputtokens" in camel:
            return camel.get("inputtokens", 0) + camel.get("outputtokens", 0)
        keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                "cache_read_input_tokens")
        return sum(numbers.get(key, 0) for key in keys) if any(key in numbers for key in keys) else None

    def usages(root):
        stack = [(root, False, None)]
        while stack:
            node, cumulative, message_id = stack.pop()
            if not isinstance(node, dict):
                continue
            cumulative = cumulative or node.get("type", node.get("kind")) in (
                "result", "turn.completed", "run_terminal")
            message_id = node.get("id", message_id)
            total = count(node.get("total_token_usage"))
            if total is not None:
                yield total, True, message_id
                continue
            total = count(node.get("last_token_usage"))
            if total is not None:
                yield total, True, message_id
                continue
            value = count(node.get("usage"))
            if value is not None:
                yield value, cumulative, message_id
                continue
            # Only usage envelopes carry counters: tool arguments and generated content can
            # contain arbitrary numbers, including examples of token counters.  A `step_update` is
            # one model call's own usage, so a stream cut off mid-turn still counts the calls it
            # finished; a `result` beside them that totals the whole conversation is not read.
            for key in reversed(("message", "payload", "info", "stream", "record", "modelUsage",
                                 "step_update")):
                child = node.get(key)
                if isinstance(child, dict):
                    stack.append((child, cumulative, message_id))

    final, messages = None, {}
    with closed_stream.open_text(
            path, archived=os.path.basename(os.fspath(path)) == "events.jsonl") as source:
        for index, event in enumerate(event_entries(source.buffer)):
            if observe is not None:
                observe(event)
            if starts_turn(event):
                final, messages = None, {}
            for value, cumulative, message_id in usages(event):
                if value == 0 and zero_is_placeholder(event):
                    continue
                if cumulative:
                    final = value
                else:
                    messages[message_id if isinstance(message_id, str) else index] = value
    return int(final) if final is not None else int(sum(messages.values())) if messages else None


class Sampler(threading.Thread):
    """Sample memory and disk allocation and checkpoint the run loop's step every 30 seconds."""

    daemon = True

    def __init__(self, run_id, *, pid=None, log=None, interval=30):
        super().__init__(name=f"agentkit-rss-{run_id}")
        self.run_id, self.pid, self.log, self.interval = run_id, pid, log, interval
        self.stop_event = threading.Event()

    def run(self):
        pid = os.getpid()
        measure = self.log is not None and self.pid in (None, pid, str(pid))
        peak = run_storage.SampledPeak()
        try:
            while not self.stop_event.wait(self.interval):
                sample_rss(self.run_id, self.pid, log=self.log)
                close_step(self.run_id, keep=True, log=self.log)
                if measure:
                    peak.observe(self.run_id, self.stop_event.is_set)
        finally:
            with contextlib.suppress(Exception):
                if self.log is not None and (unit := _run_unit(self.run_id, self.pid)):
                    log_disk_writes(host.cgroup_path(str(unit)), self.log)
            peak.log(self.log)

    def stop(self):
        self.stop_event.set()
