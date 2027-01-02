"""`delivery_latency.measure` times each change once, from its first valid approval across its
runs and heads, a review's or a run's own first (one stopped before its review's verdict), to its
first verified live moment after it, counts an unfinished change as a miss of every deadline it is
old enough for, and leaves newer changes out of both sides of a deadline; `summary` reads
durations by nearest rank."""

import itertools
import math
import os
import re
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.live_runs import LiveRuns
from agentkit import gitcall, history, suite_times, transitions
from agentkit.delivery_latency import from_handoff, measure, summary, weeks

ONE, TWO, MERGE = "a" * 40, "b" * 64, "c" * 40       # reviewed heads and merge commit
SINCE, UNTIL, NOW = 1000, 2000, 2100
TABLES = {"runs": (history.SCHEMA, history.MIGRATIONS),
          "reviews": (history.REVIEWS_SCHEMA, history.REVIEW_MIGRATIONS),
          "checks": (history.CHECKS_SCHEMA, history.CHECK_MIGRATIONS)}
REVIEW_IDS = itertools.count()
LIVE_RUN = ("INSERT INTO runs (run_id, started_at, final_state, live_at) "     # of any schema
            "VALUES ('fix-api', 1000, 'pass', 1010)")


def snapshot(*absent, encoding="UTF-8"):
    """A history snapshot with every table and column but those `absent` names, as an older install's."""
    db = sqlite3.connect(":memory:")
    db.execute(f"PRAGMA encoding = '{encoding}'")
    for table, (schema, migrations) in TABLES.items():
        if table in absent:
            continue
        omitted = {name.removeprefix(f"{table}.") for name in absent
                   if "." not in name or name.startswith(f"{table}.")}
        lines = [line for line in schema.splitlines()
                 if not any(line.lstrip().startswith(f"{name} ") for name in omitted)]
        db.execute(re.sub(r",\s*\n\)", "\n)", "\n".join(lines)))
        for name, kind in migrations:
            if name not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")} | omitted:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    return db


def run(db, run_id, started, *, change=None, state="pass", live=None, project="acme-1", prove=True, kind="task"):
    proving = prove and isinstance(live, (int, float))
    # Complete the probe at `started` when valid so future `live` receipts are tested by `live_at <= :now`.
    at = started if proving and isinstance(started, (int, float)) and math.isfinite(started) and started <= live else live
    cols = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    values = {"run_id": run_id, "repo": "acme", "started_at": started, "final_state": state,
              "live_at": live, "change": change, "suite_repository_id": project, "kind": kind,
              "finished_at": at if proving else None, "merge_sha": MERGE if proving else None}
    kept = {name: value for name, value in values.items() if name in cols}
    db.execute(f"INSERT INTO runs ({', '.join(kept)}) VALUES ({', '.join('?' for _ in kept)})",
               tuple(kept.values()))
    if proving and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checks'").fetchone():
        db.execute("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                   "VALUES (?, 'health', ?, 0, ?, ?)", (run_id, MERGE, at, at))


def approve(db, run_id, at, head=ONE, verdict="PASS"):
    db.execute("INSERT INTO reviews (run_id, review_id, verdict, approved_at, reviewed_head_sha) "
               "VALUES (?, ?, ?, ?, ?)", (run_id, f"reviewer-{next(REVIEW_IDS)}", verdict, at, head))


def first(db, run_id, at, head=ONE):
    db.execute("UPDATE runs SET first_approved_at = ?, first_approved_head = ? WHERE run_id = ?",
               (at, head, run_id))


def acme(encoding="UTF-8"):
    db = snapshot(encoding=encoding)
    # approved on an uppercase head, then its selected tests failed and the round overturned it,
    # a failed attempt's live moment no delivery; repaired on a new head
    run(db, "fix-api", 1050, state="fail", live=1150)
    approve(db, "fix-api", 1100, ONE.upper(), verdict="FAIL")
    run(db, "fix-api-2", -30, change="fix-api", live=1220)     # started before the epoch
    approve(db, "fix-api-2", 1190, TWO)
    # live once before it was approved; its approved attempt merged with no health to verify it,
    # and a repair's live moment precedes its own start
    run(db, "add-cache", 500, live=600)
    run(db, "add-cache-2", 1300, change="add-cache")
    approve(db, "add-cache-2", 1300)
    run(db, "add-cache-3", 1700, change="add-cache", live=1400)
    run(db, "add-cache-4", -math.inf, change="add-cache", live=1500)    # an overflowed start
    approve(db, "add-cache-4", 1250)
    run(db, "edge", 1000, change="", live=1060)  # approved at `since`, live at the minute
    approve(db, "edge", 1000)
    run(db, "slow", 0, change="", live=1800)     # started at the epoch, live at five minutes
    approve(db, "slow", 0)
    approve(db, "slow", 1500)
    run(db, "late", 2000, live=2010)            # approved at `until`
    approve(db, "late", 2000)
    run(db, "older", 800)                       # first approved before `since`
    approve(db, "older", 900)
    run(db, "older-2", 1200, change="older", live=1210)
    approve(db, "older-2", 1200)
    run(db, "young", 1950, live=1990)           # not five minutes old by `now`
    approve(db, "young", 1950)
    run(db, "soon", 1800, live=2200)            # five minutes old, live only after `now`
    approve(db, "soon", 1800)
    # never validly approved, its "garbled" text Python cannot decode
    run(db, "bogus", 1200, change="garbled", state="garbled", live="garbled")
    for at, head in ((2200, ONE), (1300, "0" * 40), (1300, "HEAD" * 10), (1300, ONE[:39]), (1100, ONE),
                     ("soon", ONE), (None, ONE), (1300, None), ("garbled", ONE), (1300, "garbled"),
                     (1300, ONE + "\0"), (1300, ONE.encode())):
        approve(db, "bogus", at, head)
    for table, column in (("runs", "change"), ("runs", "final_state"), ("runs", "live_at"),
                          ("reviews", "approved_at"), ("reviews", "reviewed_head_sha")):
        db.execute(f"UPDATE {table} SET {column} = CAST(X'FF' AS TEXT) WHERE {column} = 'garbled'")
    run(db, "fix-ui", 1100, live=1110, project="acme-2")    # another project named acme
    approve(db, "fix-ui", 1100)
    return db


class ProjectRuns(LiveRuns):
    def test_runs_without_suite_checks_belong_to_their_own_checkout(self):
        other = self.root / "other" / "acme"
        self.git(self.root, "clone", "-q", self.repo, other)
        one, two = (suite_times.snapshot(repo)[0] for repo in (self.repo, other))
        self.assertNotEqual(one, two)
        spawn = subprocess.Popen

        def observe(cmd, *args, **kw):
            if cmd[0] == "git":
                self.assertFalse(history._LOCK.locked())
                self.assertEqual(kw["env"].get("GIT_TERMINAL_PROMPT"), "0")
                self.assertEqual(kw["env"].get("GH_PROMPT_DISABLED"), "1")
            return spawn(cmd, *args, **kw)

        with patch.dict(os.environ, GIT_DIR=str(other / ".git"), GIT_WORK_TREE=str(other),
                        GIT_TERMINAL_PROMPT="1", GH_PROMPT_DISABLED="0"), \
                patch.object(subprocess, "Popen", observe):
            transitions.history_start({"run_id": "first", "started_at": SINCE})
            for name, repo in (("first", self.repo), ("second", other), ("first", other)):
                transitions.history_start({"run_id": name, "repo": str(repo), "started_at": SINCE})
        history.approved("first", 1100, self.base)
        history.approved("second", 1200, self.base)
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT repo FROM runs").fetchall(), [("acme",), ("acme",)])
            self.assertEqual(measure(db, SINCE, UNTIL, NOW, project=one)["unfinished"], [1000])
            self.assertEqual(measure(db, SINCE, UNTIL, NOW, project=two)["unfinished"], [900])

    def test_worktree_and_borrowed_clone_share_the_explicit_suite_key(self):
        linked, clone = self.root / "linked", self.root / "check"
        self.git(self.repo, "config", "ak.repository", "a" * 12)
        self.git(self.repo, "config", "ak.suiteRepository", "b" * 12)
        self.git(self.repo, "worktree", "add", "-q", "--detach", linked)
        gitcall.clone_borrowing(self.repo, clone, "--no-checkout")
        for repo in (self.repo, linked, clone):
            self.assertEqual(suite_times.snapshot(repo)[0], "b" * 12)
            history.start_run(repo.name, repo=repo)
            self.assertNotIn("suite_repository_id", history.get(repo.name))
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT suite_repository_id FROM runs").fetchall(), [("b" * 12,)] * 3)


class Measure(unittest.TestCase):
    def test_each_change_counts_once_from_its_first_approval_to_live(self):
        for encoding in ("UTF-8", "UTF-16le", "UTF-16be"):
            with self.subTest(encoding):
                self.assertEqual(measure(acme(encoding), SINCE, UNTIL, NOW, project="acme-1"), {
                    "latencies": [40, 60, 120, 300], "unfinished": [300, 800],
                    "completed": {"count": 4, "median": 90, "p90": 300, "p95": 300, "max": 300},
                    "deadlines": {60: {"mature": 6, "live": 2}, 300: {"mature": 5, "live": 3}}})

    def test_a_runs_first_approval_counts_with_or_without_its_review(self):
        db = acme()
        # never validly approved first: after now, before its start, on no real head, half kept
        for n, (at, head) in enumerate(((2200, ONE), (1200, ONE), (1300, "0" * 40), (1300, "HEAD" * 10),
                                        (1300, None), (None, ONE), ("soon", ONE))):
            run(db, f"void-{n}", 1300, change="void", live=1310)
            first(db, f"void-{n}", at, head)
        self.assertEqual(measure(db, SINCE, UNTIL, NOW, project="acme-1"),
                         measure(acme(), SINCE, UNTIL, NOW, project="acme-1"))
        run(db, "stopped", 1400, state="running")   # stopped in its chosen tests: no review row
        first(db, "stopped", 1400)
        run(db, "add-index", 1500, live=1560)       # its review's approval kept after its own
        first(db, "add-index", 1500, TWO)
        approve(db, "add-index", 1550)
        run(db, "fix-api-3", 1060, change="fix-api", state="stopped")   # an earlier attempt's
        first(db, "fix-api-3", 1080, TWO)
        self.assertEqual(measure(db, SINCE, UNTIL, NOW, project="acme-1"), {
            "latencies": [40, 60, 60, 140, 300], "unfinished": [300, 700, 800],
            "completed": {"count": 5, "median": 60, "p90": 300, "p95": 300, "max": 300},
            "deadlines": {60: {"mature": 8, "live": 3}, 300: {"mature": 7, "live": 4}}})

    def test_evidence_counts_once_now_reaches_it(self):
        db = acme()
        earlier, later = (measure(db, SINCE, UNTIL, now, project="acme-1") for now in (1900, 2250))
        self.assertEqual((earlier["latencies"], earlier["unfinished"]), ([60, 120, 300], [100, 600]))
        self.assertEqual((later["latencies"], later["unfinished"]), ([40, 60, 120, 300, 400], [950]))
        self.assertEqual(later["deadlines"][300], {"mature": 6, "live": 4})

    def test_a_project_is_its_exact_repository_id_never_its_name(self):
        db = acme()
        self.assertEqual(measure(db, SINCE, UNTIL, NOW, project="acme-2")["latencies"], [10])
        self.assertEqual(measure(db, SINCE, UNTIL, NOW)["latencies"], [10, 40, 60, 120, 300])
        self.assertEqual(measure(db, SINCE, UNTIL, NOW)["deadlines"][60], {"mature": 7, "live": 3})
        nothing = measure(db, SINCE, UNTIL, NOW, project="acme")
        self.assertEqual((nothing["latencies"], nothing["unfinished"], nothing["deadlines"][300]),
                         ([], [], {"mature": 0, "live": 0}))

    def test_a_history_keeping_no_approval_times_gives_no_measurement(self):
        db = snapshot("approved_at", "reviewed_head_sha")
        db.execute(LIVE_RUN)
        self.assertIsNone(measure(db, SINCE, UNTIL, NOW))
        db.execute("DROP TABLE reviews")
        self.assertIsNone(measure(db, SINCE, UNTIL, NOW))

    def test_a_history_keeping_no_first_approvals_reads_its_reviews(self):
        db = snapshot("first_approved_at", "first_approved_head")
        run(db, "fix-api", 1000, live=1010)
        approve(db, "fix-api", 1000)
        self.assertEqual(measure(db, SINCE, UNTIL, NOW)["latencies"], [10])

    def test_a_project_needs_runs_keeping_their_repository(self):
        db = snapshot("suite_repository_id")
        run(db, "fix-api", 1000, live=1010)
        approve(db, "fix-api", 1000)
        self.assertIsNone(measure(db, SINCE, UNTIL, NOW, project="acme-1"))
        self.assertEqual(measure(db, SINCE, UNTIL, NOW)["latencies"], [10])

    def test_a_bare_receipt_without_merge_or_probe_stays_unfinished(self):
        for absent in ((), ("checks",), ("merge_sha",)):
            with self.subTest(absent=absent):
                db = snapshot(*absent)
                db.execute(LIVE_RUN)
                approve(db, "fix-api", 1000)
                found = measure(db, SINCE, UNTIL, NOW)
                self.assertEqual((found["latencies"], found["unfinished"], found["deadlines"]),
                                 ([], [1100], {60: {"mature": 1, "live": 0}, 300: {"mature": 1, "live": 0}}))


def phase(db, run_id, name, start, end):
    db.execute("INSERT INTO phases (run_id, phase, started_at, ended_at) VALUES (?, ?, ?, ?)",
               (run_id, name, start, end))


def handoff(db, run_id, start, at):
    phase(db, run_id, "executor", start, at)
    phase(db, run_id, "done-when", at, at)


class Handoff(unittest.TestCase):
    def history(self, *absent):
        db = snapshot(*absent)
        self.addCleanup(db.close)
        db.execute(history.PHASES_SCHEMA)
        return db

    def test_first_handoff_survives_failed_checks_retries_and_late_proof(self):
        db = self.history()
        run(db, "earlier", 800, change="fix-api", live=850)
        run(db, "fix-api", 900, kind="follow-up", state="fail", live=1120)
        phase(db, "fix-api", "done-when", 910, 920)
        handoff(db, "fix-api", 930, SINCE)
        handoff(db, "fix-api", 1150, 1200)
        run(db, "retry", 1300, change="fix-api", state="stopped")
        handoff(db, "retry", 1310, 1320)
        run(db, "repair", 1400, change="fix-api", kind="repair", live=1700)
        approve(db, "repair", 1500)
        db.execute("UPDATE checks SET started_at=1690, finished_at=1710 WHERE run_id='repair'")
        db.execute("PRAGMA query_only = ON")
        self.assertEqual(measure(db, SINCE, UNTIL, NOW)["latencies"], [210])
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW)["latencies"], [710])
        self.assertEqual(from_handoff(db, SINCE, UNTIL, 1700)["unfinished"], [700])
        self.assertEqual(from_handoff(db, SINCE + 1, UNTIL, NOW)["latencies"], [])

    def test_pr_arrival_includes_wait_and_fixer_and_needs_no_review(self):
        db = self.history("reviews", "first_approved_at", "first_approved_head")
        run(db, "outside", 1100, kind="PR", live=1160)
        run(db, "own", 1200, kind="seat PR", live=1500)
        phase(db, "own", "slot wait", 1200, 1300)
        handoff(db, "own", 1300, 1400)
        run(db, "late", UNTIL, kind="PR")
        run(db, "red", 1500, state="fail")
        handoff(db, "red", 1600, 1800)
        run(db, "stopped", 1900, state="stopped")
        handoff(db, "stopped", 1910, 1950)
        self.assertIsNone(measure(db, SINCE, UNTIL, NOW))
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW), {
            "latencies": [60, 300], "unfinished": [150, 300],
            "completed": summary([60, 300]),
            "deadlines": {60: {"mature": 4, "live": 1}, 300: {"mature": 3, "live": 2}}})

    def test_only_exact_transitions_in_one_run_count(self):
        db = self.history()
        run(db, "checkpoint", 1000, state="running")
        phase(db, "checkpoint", "executor", 1000, 1010)
        phase(db, "checkpoint", "done-when", 1010.001, 1020)
        run(db, "preflight", 1000, kind="repair", change="checkpoint")
        phase(db, "preflight", "done-when", 1010, 1050)
        phase(db, "preflight", "executor", 1050, 1100)
        phase(db, "preflight", "slot wait", 1100, 1120)
        run(db, "now", NOW)
        handoff(db, "now", NOW, NOW)
        self.assertEqual(from_handoff(db, SINCE, math.inf, NOW)["unfinished"], [0])

    def test_bad_rows_do_not_hide_valid_handoffs(self):
        db = self.history()
        for n, (started, executor, at) in enumerate((
                (-math.inf, 1000, 1100), (None, 1000, 1100), (1000, 999, 1100), (1000, 1101, 1100),
                (1000, None, 1100), (1000, "bad", 1100), (0, 0, 0), (1000, 1000, "soon"),
                (1000, 1100, math.inf), (1000, 1100, NOW + 1))):
            run(db, str(n), started)
            handoff(db, str(n), executor, at)
        for n, kind in enumerate((None, "", b"task")):
            run(db, f"unknown-{n}", 1100, kind=kind)
            handoff(db, f"unknown-{n}", 1100, 1150)
        run(db, "future", NOW + 1, kind="seat PR")
        run(db, "undated", 0, kind="PR")
        handoff(db, "undated", 1100, 1150)
        run(db, "valid", 1100)
        handoff(db, "valid", 1100, 1200)
        db.execute("UPDATE phases SET started_at=CAST(X'FF' AS TEXT) WHERE started_at='bad'")
        self.assertEqual(from_handoff(db, -math.inf, math.inf, NOW)["unfinished"], [900])

    def test_project_scopes_both_handoffs_and_proof(self):
        db = self.history()
        run(db, "fix", 1000, kind="PR", live=1110)
        db.execute("UPDATE checks SET exit=1")
        run(db, "unprobed", 1100, kind="PR", live=1140, prove=False)
        run(db, "other", 1200, change="fix", kind="PR", live=1300, project="acme-2")
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW, "acme-1")["unfinished"], [1000, 1100])
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW, "acme-2")["latencies"], [100])
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW, "acme")["latencies"], [])

    def test_legacy_history_needs_kinds_and_phases_but_keeps_unproven_work(self):
        db = self.history("checks", "suite_repository_id")
        run(db, "outside", 1100, kind="PR", live=1300)
        self.assertEqual(from_handoff(db, SINCE, UNTIL, NOW)["unfinished"], [1000])
        self.assertIsNone(from_handoff(db, SINCE, UNTIL, NOW, "acme-1"))
        db.execute("DROP TABLE phases")
        self.assertIsNone(from_handoff(db, SINCE, UNTIL, NOW))
        db.execute("CREATE TABLE phases (run_id TEXT, phase TEXT, started_at REAL)")
        self.assertIsNone(from_handoff(db, SINCE, UNTIL, NOW))
        self.assertIsNone(from_handoff(self.history("runs.kind"), SINCE, UNTIL, NOW))


class Weeks(unittest.TestCase):
    def history(self, *absent, encoding="UTF-8", phases=True):
        db = snapshot(*absent, encoding=encoding)
        self.addCleanup(db.close)
        if phases:
            db.execute(history.PHASES_SCHEMA)
        return db

    def check(self, db, now=3000, week=1000):
        expected = ([measure(db, now - week, math.inf, now), measure(db, now - 2 * week, now - week, now)],
                    [from_handoff(db, now - week, math.inf, now), from_handoff(db, now - 2 * week, now - week, now)])
        sql = []
        db.set_trace_callback(sql.append)
        try:
            got = weeks(db, now, week)
        finally:
            db.set_trace_callback(None)
        self.assertEqual(got, expected)
        return got[0], got[1], [stmt for stmt in sql if "health" in stmt]

    def test_both_clocks_share_one_live_proof_query_across_both_weeks(self):
        db = self.history()
        run(db, "orders", 900, state="fail")
        handoff(db, "orders", 1499, 1500)
        run(db, "cure", 1900, kind="repair", live=2450, change="orders")
        handoff(db, "cure", 2099, 2100)
        approve(db, "cure", 2140)
        run(db, "edge", 2000, kind="seat PR", live=2100)
        approve(db, "edge", 2010)
        run(db, "open", 2999, kind="PR", state="running")
        run(db, "stopped", 2500, state="stopped")
        first(db, "stopped", 2600)
        run(db, "past", 900, kind="PR", live=2820)
        approve(db, "past", 2330)
        run(db, "lost", 1000, kind="PR", live=2120, prove=False)
        db.execute("PRAGMA query_only = ON")
        approvals, handoffs, sql = self.check(db)
        self.assertEqual((approvals[0]["latencies"], approvals[0]["unfinished"]), ([90, 310, 490], [400]))
        self.assertEqual((handoffs[0]["latencies"], handoffs[0]["unfinished"]), ([100], [1]))
        self.assertEqual((handoffs[1]["latencies"], handoffs[1]["unfinished"]), ([950], [2000]))
        self.assertEqual(len(sql), 1)

    def test_each_clock_filters_live_attempts_by_its_own_start_and_receipt(self):
        db = self.history()
        run(db, "ready", 945, kind="PR", live=1800)
        approve(db, "ready", 1870)
        db.execute("UPDATE checks SET started_at=1799, finished_at=1970 WHERE run_id='ready'")
        run(db, "retry", 2010, change="ready", live=2300)
        handoff(db, "retry", 2199, 2200)
        approve(db, "retry", 2250)
        run(db, "bill", 999, live=1200)
        handoff(db, "bill", 1798, 1799)
        approve(db, "bill", 1000)
        run(db, "again", 2000, change="bill", kind="PR", live=2499)
        approve(db, "again", 2200)
        run(db, "split", 1100, live=1250)
        approve(db, "split", 1150)
        run(db, "split-2", 1400, change="split", state="running")
        handoff(db, "split-2", 1499, 1500)
        approvals, handoffs, sql = self.check(db)
        self.assertEqual(approvals[1]["latencies"], [100, 200, 430])
        self.assertEqual((handoffs[1]["latencies"], handoffs[1]["unfinished"]), ([700], [1500]))
        self.assertEqual(len(sql), 1)

    def test_partial_and_legacy_schemas_keep_each_clocks_behavior(self):
        db = self.history("first_approved_at", "first_approved_head")
        run(db, "solo", 1900, live=2010)
        handoff(db, "solo", 1932, 1933)
        approve(db, "solo", 2000)
        _, _, sql = self.check(db)
        self.assertEqual(len(sql), 1)

        for absent, drop_phases, expect_a, expect_b, health_sql in (
                (("checks",), False, True, True, 0),
                (("merge_sha",), False, True, True, 0),
                (("checks.tree",), False, True, True, 0),
                ((), True, True, False, None),
                (("checks",), True, True, False, None),
                (("runs.kind",), False, True, False, None),
                (("reviews",), False, False, True, None),
                (("reviews.approved_at",), False, False, True, None),
                (("reviews",), True, False, False, 0)):
            with self.subTest(absent=absent, drop_phases=drop_phases):
                legacy = self.history(*absent, phases=not drop_phases)
                run(legacy, "item", 1900, live=2010, prove="checks.tree" not in absent)
                if not drop_phases:
                    handoff(legacy, "item", 1932, 1933)
                if "reviews" not in absent and "reviews.approved_at" not in absent:
                    approve(legacy, "item", 2000)
                run(legacy, "old", 1000, kind="PR", state="fail")
                approvals, handoffs, sql = self.check(legacy)
                self.assertEqual(approvals[0] is not None, expect_a)
                self.assertEqual(handoffs[0] is not None, expect_b)
                if health_sql is not None:
                    self.assertEqual(len(sql), health_sql)

    def test_limits_stop_encodings_and_invalid_week(self):
        for encoding in ("UTF-8", "UTF-16le", "UTF-16be"):
            with self.subTest(encoding=encoding):
                db = self.history(encoding=encoding)
                run(db, "fix", 1500, change="garbled", live=1600)
                handoff(db, "fix", 1500, 1520)
                approve(db, "fix", 1550)
                db.execute("UPDATE runs SET change = CAST(X'FF' AS TEXT) WHERE change = 'garbled'")
                approvals, handoffs, sql = self.check(db)
                self.assertEqual((approvals[1]["latencies"], handoffs[1]["latencies"], len(sql)), ([50], [80], 1))

        db = self.history()
        db.execute("CREATE INDEX checks_run_id ON checks(run_id)")
        run(db, "fix-api", 2000, live=2010)
        handoff(db, "fix-api", 2000, 2005)
        approve(db, "fix-api", 2008)
        db.execute("ANALYZE")

        def steps():
            ticks = []
            db.set_progress_handler(lambda: ticks.append(1), 100)
            try:
                approvals, handoffs = weeks(db, 3000, 1000)
            finally:
                db.set_progress_handler(None, 0)
            self.assertEqual((approvals[0]["latencies"], handoffs[0]["latencies"]), ([2], [5]))
            return len(ticks)

        small = steps()
        db.executemany("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                       "VALUES (?, 'health', ?, 0, 1, 2)", ((f"old-{n}", MERGE) for n in range(10000)))
        self.assertLess(steps(), 4 * (small + 1))

        for bad in (0, -1, -0.5, float("nan"), True, False):
            with self.assertRaises(ValueError):
                weeks(db, 3000, bad)

        interrupted = []
        def stop_once():
            interrupted.append(1)
            return len(interrupted) == 1
        db.set_progress_handler(stop_once, 1)
        try:
            self.assertEqual(weeks(db, 3000, 1000), ([None, None], [None, None]))
        finally:
            db.set_progress_handler(None, 0)
        self.assertEqual(len(interrupted), 1)

        for name, cap in (("SQL_LENGTH", 2048), ("SQL_LENGTH", 1850), ("SQL_LENGTH", 100),
                          ("COLUMN", 9), ("COLUMN", 8), ("COMPOUND_SELECT", 2)):
            with self.subTest(limit=name, cap=cap):
                limited = self.history()
                limited.execute("CREATE INDEX checks_run_id ON checks(run_id)")
                run(limited, "acme", 2850, kind="PR", live=2970)
                approve(limited, "acme", 2940)
                limited.execute("PRAGMA query_only = ON")
                limited.setlimit(getattr(sqlite3, f"SQLITE_LIMIT_{name}"), cap)
                self.check(limited)


class Summary(unittest.TestCase):
    def test_nearest_rank(self):
        self.assertEqual(summary(range(20, 0, -1)),
                         {"count": 20, "median": 10.5, "p90": 18, "p95": 19, "max": 20})
        self.assertEqual(summary([5, 1, 3]), {"count": 3, "median": 3, "p90": 5, "p95": 5, "max": 5})

    def test_no_samples_are_unknown(self):
        self.assertEqual(summary([]), {"count": 0, "median": None, "p90": None, "p95": None, "max": None})


if __name__ == "__main__":
    unittest.main()
