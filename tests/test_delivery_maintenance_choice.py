"""A file earns a review by repeated suite cost or by consistently missing the delivery deadline."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from enum import StrEnum
from fractions import Fraction
import hashlib
from itertools import count
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import test_delivery_scoreboard_proof as proof
from test_delivery_slow_evidence import A, B, C, CMD, COLUMN, D, REPO, T1, T2, T3, T4, UNICODE, head, slow
from agentkit import (batch_replay, care_claim, care_release, deliver, delivery_latency, history,
                      landing_history, record, suite_care, suite_maintenance)

DONE = {"state": "pass", "verdict": "PASS", "target": "main", "repo": "/tmp/acme", "run_id": "done",
        "started_at": 12.0, "finished_at": 23.0, "merged": True, "live_at": 26.0,
        "pr": "https://github.com/acme/acme/pull/1", "branch": "fix", "delivery_sha": A,
        "delivery_origin": "https://github.com/acme/acme", "merge_sha": C, "reviewed_sha": D,
        "policy": {"review_rounds": 3}, "reviewers": ["bee"], "executor": "ant", "reviewer": "bee",
        "review": {"executor": "ant", "reviewer": "bee", "verdict": "PASS", "head_sha": A,
                   "passed_head_sha": D, "tree_sha": T2, "done_when": True, "returncode": 0,
                   "reviewer_provider": "lab", "executor_provider": "other"},
        "final_check": {"outcome": "passed", "where": "landing", "sha": A, "tree_sha": T2,
                        "tested": T2, "suite": CMD}}


def probes(*rows):
    return ("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) VALUES "
            + ", ".join(f"('done', {row})" for row in rows)
            + "; UPDATE checks SET command='deploy' WHERE kind='deployed'")


def key(path=UNICODE, blob=A):
    return hashlib.sha256(json.dumps(["main", REPO, CMD, path, blob]).encode()).hexdigest()


class MaintenanceChoice(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(landing_history.SCHEMA)
        self.db.execute(COLUMN)
        self.at = 0

    def add(self, tree, files, total=100000.0, pieces=3):
        report = None if files is None else slow(files, total=total, pieces=pieces)
        self.at += 1
        self.db.execute(
            "INSERT INTO landing_decisions (line, tree_sha, head_sha, decision, outcome, started_at, "
            "finished_at, after_check, through_check, maintenance, run_id, members, batch_size) "
            "VALUES ('main', ?, ?, 'check', 'pass', ?, ?, 0, ?, ?, 'leader', "
            "'[\"base\", \"leader\", \"work\"]', 2)",
            (tree, head(tree), self.at - 1, self.at, pieces, report))

    def choice(self, tree=T3, until=100, asked=()):
        return suite_maintenance.earned(self.db, "main", REPO, CMD, tree, until, asked)

    def passes(self, *trees):
        self.db.execute(landing_history._REPLAY_INDEX)
        for tree in trees:
            self.add(tree, {UNICODE: (A, 600.0)})
        self.db.commit()

    def offer(self, tree=T2, until=100, member="work", asked=()):
        return suite_maintenance.offer(self.db, "main", REPO, CMD, tree, until, member, asked)

    def claim(self, child, prior=None, line="main", request=None, ticket=None):
        """Request on the line's newest decision as read now, unless given an older ticket."""
        ticket = ticket or care_claim.ticket(self.db, line)
        return care_claim.reserve(self.db, line, ticket, REPO, request or key(), child, prior)

    def claims(self, *keys):
        return care_claim.held(self.db, REPO), *(care_claim.asked(self.db, k) for k in keys)

    def test_one_request_per_measured_close_and_per_repository_kept_once_complete(self):
        self.passes(T1, T2, T3)
        self.db.execute("UPDATE landing_decisions SET line='side' WHERE rowid=3")
        self.db.commit()
        old = care_claim.ticket(self.db, "main")
        self.assertEqual(old, (2, "main", "leader", T2, head(T2), '["base", "leader", "work"]', 2,
                               "check", 1.0, 2.0, "pass", 0, 3,
                               slow({UNICODE: (A, 600.0)}, total=100000.0)))
        self.assertEqual(self.claims(key()), (None, None))
        self.db.execute("INSERT INTO landing_decisions (line, decision) VALUES ('main', 'hold')")
        self.assertFalse(self.claim("theirs", ticket=old))
        self.assertTrue(self.db.in_transaction)
        self.db.commit()
        self.assertFalse(self.claim("late", ticket=old))
        self.db.execute("DELETE FROM landing_decisions WHERE decision='hold'")
        self.db.commit()
        self.assertFalse(self.claim("side", line="side", ticket=old))
        for change in ("decision='hold'", "outcome='fail'", "maintenance=NULL"):
            self.db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=2")
            self.db.commit()
            self.assertFalse(self.claim("unmeasured"))
            self.db.execute("UPDATE landing_decisions SET decision='check', outcome='pass', "
                            "maintenance=? WHERE rowid=2", old[-1:])
        self.db.commit()
        self.assertTrue(self.claim("staged", ticket=old))
        self.assertEqual(self.claims(key()), ((key(), "staged"), "staged"))
        self.assertFalse(care_claim.reserve(self.db, "main", old, "fedcba987654", "k2", "other"))
        for prior in (None, (key(), "gone", "unused"), ("k2", "staged", "complete")):
            self.assertFalse(self.claim("side", prior, "side", "k2"))
        self.assertTrue(self.claim("child", (key(), "staged", "unused")))
        self.assertTrue(self.claim("side", (key(), "child", "complete"), "side", "k2"))
        self.assertEqual(self.claims(key(), "k2"), (("k2", "side"), "child", "side"))
        self.add(T4, {UNICODE: (A, 600.0)})
        self.db.commit()
        prior = ("k2", "side", "unused")
        self.assertFalse(self.claim("fresh", prior))
        self.assertFalse(self.claim("child", prior, request="k3"))
        self.assertTrue(self.claim("side", prior, request="k2"))
        self.assertEqual(self.claims(key(), "k2"), (("k2", "side"), "child", "side"))
        self.assertEqual(self.db.execute("SELECT care_key, care_child FROM landing_decisions "
                                         "WHERE coalesce(care_key, care_child) NOTNULL").fetchall(),
                         [(key(), "child"), ("k2", "side")])

    def test_an_interrupted_request_is_whole_or_absent_and_the_next_finishes_it(self):
        self.passes(T1, T2)
        ticket = care_claim.ticket(self.db, "main")
        pristine = self.enterContext(closing(sqlite3.connect(":memory:")))
        for child, prior, before in (("staged", None, None),
                                     ("child", (key(), "staged", "unused"), (key(), "staged"))):
            self.db.backup(pristine)
            for stop in count(1):
                for persistent in (False, True):
                    pristine.backup(self.db)
                    ticks = count(1)
                    self.db.set_progress_handler(
                        lambda: (n := next(ticks)) == stop or persistent and n > stop, 1)
                    claimed = self.claim(child, prior, ticket=ticket)
                    self.db.set_progress_handler(None, 0)
                    self.assertFalse(self.db.in_transaction)
                    if not claimed:
                        self.assertEqual(self.claims(), (before,))
                        self.assertTrue(self.claim(child, prior, ticket=ticket))
                    self.assertEqual(self.claims(), ((key(), child),))
                if next(ticks) <= stop:
                    break

    def test_unrelated_landings_cost_a_request_no_scan(self):
        self.passes(T1, T2)
        self.assertTrue(self.claim("a"))
        self.db.execute("ANALYZE")
        self.db.executemany("INSERT INTO landing_decisions (line, decision) VALUES (?, ?)",
                            [("other", "check"), ("main", "probe"), ("main", "narrow"),
                             ("other", "hold")] * 10000)
        self.db.commit()
        # A scan takes a step per landing; a whole request took about 700 (SQLite 3.46).
        self.db.set_progress_handler(lambda: 1, 1000)
        self.assertTrue(self.claim("b", (key(), "a", "unused")))

    def test_no_report_yet_or_an_index_built_otherwise_takes_no_claim(self):
        self.db.execute("ALTER TABLE landing_decisions DROP COLUMN maintenance")
        self.db.execute(landing_history._REPLAY_INDEX)
        self.db.execute("INSERT INTO landing_decisions (line, decision, started_at) "
                        "VALUES ('main', 'hold', 1)")
        self.db.commit()
        self.assertEqual(care_claim.ticket(self.db, "main"),
                         (1, "main", *[None] * 5, "hold", 1.0, *[None] * 5))
        self.assertFalse(self.claim("a"))
        self.db.execute(COLUMN)
        self.passes(T1, T2)
        ticket = care_claim.ticket(self.db, "main")
        self.db.execute("DROP INDEX ak_landing_batch_replay")
        for replay in ("CREATE INDEX ak_landing_batch_replay ON landing_decisions(line)",
                       "CREATE INDEX ak_landing_batch_replay ON landing_decisions(line, started_at) "
                       f"WHERE {landing_history.REPLAY}", landing_history._REPLAY_INDEX):
            self.assertRaises(sqlite3.OperationalError, care_claim.ticket, self.db, "main")
            self.assertFalse(self.claim("a", ticket=ticket))
            self.db.execute("DROP INDEX IF EXISTS ak_landing_batch_replay")
            self.db.execute(replay)
        self.assertTrue(self.claim("a"))
        self.db.execute("DROP INDEX ak_care_key")
        self.db.execute("CREATE UNIQUE INDEX ak_care_key ON landing_decisions(line, care_key) "
                        "WHERE care_key IS NOT NULL")
        # Statistics of a long history make SQLite skip-scan it line by line rather than refuse it.
        self.db.executescript("ANALYZE ak_landing_batch_replay; INSERT INTO sqlite_stat1 VALUES "
                              "('landing_decisions', 'ak_care_key', '100000 50000 1'); "
                              "ANALYZE sqlite_schema")
        self.assertFalse(self.claim("b", (key(), "a", "unused")))
        self.assertRaises(sqlite3.OperationalError, care_claim.asked, self.db, key())
        self.db.execute("DROP INDEX ak_care_key")
        self.assertFalse(self.claim("b", (key(), "a", "unused")))
        self.assertEqual(care_claim.held(self.db, REPO), (key(), "a"))

    def test_competing_requests_take_one_claim_and_none_waits_for_a_writer(self):
        self.passes(T1, T2)
        path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "history.db")
        self.db.execute("VACUUM INTO ?", (path,))
        # As every ak writer opens history.db; this one keeps its WAL open throughout.
        self.enterContext(closing(sqlite3.connect(path))).execute("PRAGMA journal_mode=WAL")
        ticket, children = care_claim.ticket(self.db, "main"), [f"child-{i}" for i in range(12)]
        start = threading.Barrier(len(children))

        def request(child, prior=(key(), "staged", "unused"), trace=None):
            with closing(sqlite3.connect(path, timeout=600)) as db:
                db.set_trace_callback(trace)
                claimed = care_claim.reserve(db, "main", ticket, REPO, key(), child, prior)
                return claimed, db.in_transaction

        # Another checkout's first use, which claims nothing, adds the columns after this one found
        # none and before it takes the writer.
        self.assertEqual(request("staged", None, lambda sql: sql == "BEGIN IMMEDIATE" and request(
            "other", ("other", "other", "unused"))), (True, False))

        with ThreadPoolExecutor(len(children)) as pool:
            outcomes = list(pool.map(lambda child: (start.wait(), request(child))[1], children))
        winner, = (child for child, (claimed, _) in zip(children, outcomes) if claimed)
        with closing(sqlite3.connect(path, check_same_thread=False)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            # A request that waited would get in once this writer gave up, and claim.
            later = threading.Timer(120, writer.rollback)
            later.start()
            outcomes.append(request("waited", (key(), winner, "unused")))
            later.cancel()
            self.assertEqual((outcomes.count((False, False)), care_claim.held(writer, REPO)),
                             (12, (key(), winner)))

    def test_earned_still_looks_back_across_failures_and_unfinished_checks(self):
        for tree in (T1, T2, T3):
            self.add(tree, {UNICODE: (A, 600.0)})
        self.db.execute("UPDATE landing_decisions SET outcome='fail' WHERE rowid=2")
        self.db.execute("INSERT INTO landing_decisions (line, decision, started_at) "
                        "VALUES ('main', 'check', 4)")
        self.assertEqual(self.choice(), (UNICODE, A, 2, Fraction(1), key()))

    def test_a_full_database_keeps_the_report_even_when_the_index_does_not_fit(self):
        files = {UNICODE: (A, 600.0)}
        self.add(T1, files)
        self.add(T2, None)
        self.db.commit()
        pages, = self.db.execute("PRAGMA page_count").fetchone()
        self.db.execute(f"PRAGMA max_page_count={pages}")
        stack = self.db.execute("SELECT line, run_id, tree_sha, members, batch_size "
                                "FROM landing_decisions WHERE rowid=2").fetchone()
        with self.assertRaises(sqlite3.Error) as error, self.db:
            landing_history._record_maintenance(self.db, slow(files, total=800.0), 2, stack,
                                                head(T2), 1, 2, 0, 3)
        self.assertEqual(error.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        self.assertEqual(self.choice(T2), (UNICODE, A, 2, Fraction(1), key()))
        self.assertIsNone(self.offer())

    def test_only_the_last_batch_member_can_use_the_latest_close(self):
        self.passes(T1, T2)
        self.assertEqual(self.offer(), (UNICODE, A, 2, Fraction(1), key()))
        for member in ("base", "leader", "other", "Work"):
            self.assertIsNone(self.offer(member=member))
        self.assertIsNone(self.offer(T1))
        self.assertIsNone(self.offer(asked=[key()]))
        for repository, command in ((REPO.upper(), CMD), (REPO, CMD + " ")):
            self.assertIsNone(suite_maintenance.offer(
                self.db, "main", repository, command, T2, 100, "work"))
        self.db.execute("UPDATE landing_decisions SET members='[\"work\", \"work\"]' WHERE rowid=2")
        self.assertIsNone(self.offer())

    def test_a_new_decision_supersedes_even_the_same_tree(self):
        self.passes(T1, T2, T2)
        self.assertEqual(self.offer(), (UNICODE, A, 2, Fraction(1), key()))
        self.assertIsNone(self.offer(until=3))
        self.assertIsNone(self.offer(until=2.5))
        for change in ("decision='hold'", "finished_at=NULL", "outcome=NULL", "outcome='fail'",
                       "maintenance=NULL", "batch_size=0", "members='[\"next\"]', batch_size=1"):
            with self.subTest(change=change):
                self.db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=3")
                self.assertIsNone(self.offer())
            self.db.rollback()

    def test_only_clean_checks_after_a_disputed_check_count(self):
        self.passes(T1, T2, T3)
        for change in ("outcome='fail'", "finished_at=NULL", "finished_at=2.5", "started_at=3",
                       "outcome='fail', tree_sha=CAST(x'ff' AS TEXT)", "started_at=CAST(x'ff' AS TEXT)",
                       "maintenance=NULL", "maintenance=CAST(maintenance AS BLOB)", "through_check=2",
                       f"head_sha='{head(T3)}'", f"tree_sha='{A}'"):
            with self.subTest(change=change):
                self.db.execute(f"UPDATE landing_decisions SET {change} WHERE rowid=2")
                self.assertIsNone(self.offer(T3))
                self.add(T4, {UNICODE: (A, 600.0)})
                self.assertEqual(self.offer(T4), (UNICODE, A, 2, Fraction(1), key()))
            self.db.rollback()

    def test_holds_count_toward_the_limit_but_do_not_break_a_streak(self):
        self.passes(T1)
        self.db.executemany("INSERT INTO landing_decisions (line, decision, members) "
                            "VALUES ('main', 'hold', CAST(x'ff' AS TEXT))",
                            [()] * (batch_replay.LIMIT - 2))
        self.add(T2, {UNICODE: (A, 600.0)})
        self.assertEqual(self.offer(), (UNICODE, A, 2, Fraction(1), key()))
        self.add(T2, {UNICODE: (A, 600.0)})
        self.assertIsNone(self.offer())

    def test_the_index_is_required_and_unrelated_decisions_cost_no_scan(self):
        self.passes(T1, T2)
        self.db.execute("ANALYZE")
        self.db.executemany("INSERT INTO landing_decisions (line, decision) VALUES (?, ?)",
                            [("other", "check"), ("main", "probe"), ("main", "narrow")] * 10000)
        self.db.execute("PRAGMA query_only=ON")
        self.db.set_progress_handler(lambda: 1, 500)
        self.assertEqual(self.offer(), (UNICODE, A, 2, Fraction(1), key()))
        self.db.set_progress_handler(None, 0)
        self.db.execute("PRAGMA query_only=OFF")
        self.db.execute("DROP INDEX ak_landing_batch_replay")
        self.assertIsNone(self.offer())

    def test_deadline_requires_every_miss_and_a_full_budget_after_the_largest(self):
        for tree, at, below, met in ((T1, 450.0, 450.0, 900.0), (T2, 450.0, 449.0, 300.0),
                                     (T3, 700.0, 700.0, 900.0)):
            self.add(tree, {UNICODE: (A, at), "below": (A, below), "met": (A, met)})
        self.assertEqual(self.choice(), (UNICODE, A, 3, Fraction(1), key()))
        self.assertIsNone(self.choice(asked=[key()]))

    def test_longest_target_and_exact_fractional_overruns(self):
        for tree, seconds in ((T1, 15.1), (T2, 40.0), (T3, 15.2)):
            self.add(tree, {UNICODE: (A, seconds)})
        with patch.object(delivery_latency, "TARGETS", (10, 5)):
            score = (Fraction(15.1) + Fraction(15.2) - 20) / 10
            self.assertEqual(self.choice(), (UNICODE, A, 3, score, key()))

    def test_drop_largest_share_even_when_a_different_run_took_longest(self):
        self.add(T1, {UNICODE: (A, 25.0)}, 100.0, 2)
        self.add(T2, {UNICODE: (A, 1.0)}, 1.0, 8)
        self.add(T3, {UNICODE: (A, 1.5)}, 2.0)
        self.assertEqual(self.choice(), (UNICODE, A, 3, Fraction(1), key()))

    def test_suite_cost_can_outweigh_repeated_deadline_misses(self):
        for tree in (T1, T2, T3):
            self.add(tree, {UNICODE: (A, 450.0)}, 600.1)
        self.assertEqual(self.choice(), (UNICODE, A, 3, 900 / Fraction(600.1), key()))

    def test_stored_shares_just_below_one_do_not_round_up(self):
        for tree, seconds in ((T1, 0.1), (T2, 0.2), (T3, 0.7), (T4, 1.0)):
            self.add(tree, {UNICODE: (A, seconds)}, 1.0)
        self.assertIsNone(self.choice(T4))

    def test_highest_score_then_literal_path_then_next_unasked(self):
        for tree in (T1, T2, T3):
            self.add(tree, {"a": (A, 450.0), "Z": (A, 450.0), UNICODE: (A, 600.0)})
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.choice(), (UNICODE, A, 3, Fraction(2), key()))
        self.assertEqual(self.choice(asked=[key()]), ("Z", A, 3, Fraction(1), key("Z")))
        self.assertEqual(self.choice(asked=[key(), key("Z")]), ("a", A, 3, Fraction(1), key("a")))

    def test_same_key_when_the_winning_measure_changes_but_new_blob_earns_its_own(self):
        for tree in (T1, T2):
            self.add(tree, {UNICODE: (A, 600.0)}, 800.0)
        self.assertEqual(self.choice(T2), (UNICODE, A, 2, Fraction(1), key()))
        self.add(T3, {UNICODE: (A, 1.0)}, 1.0)
        self.assertEqual(self.choice(), (UNICODE, A, 3, Fraction(3, 2), key()))
        self.assertIsNone(self.choice(asked=[key()]))
        self.add(T4, {UNICODE: (B, 600.0)})
        self.assertIsNone(self.choice(T4))
        self.add("5" * 40, {UNICODE: (B, 600.0)})
        self.assertEqual(self.choice("5" * 40, asked=[key()]), (UNICODE, B, 2, Fraction(1), key(blob=B)))

    def test_only_the_latest_distinct_trees_before_until_with_unbroken_reports(self):
        files = {UNICODE: (A, 600.0)}
        self.add(T1, files)
        self.add(T1, files)
        self.assertIsNone(self.choice(T1))
        self.add(T2, files)
        self.assertIsNone(self.choice(T1))
        self.add(T3, None)
        self.assertEqual(self.choice(T2, until=4), (UNICODE, A, 2, Fraction(1), key()))
        self.assertIsNone(self.choice(T2))
        self.add(T4, files)
        self.assertIsNone(self.choice(T4))

    def nominate(self, now=27, asked=(), line="main", **fields):
        return suite_care.nominate({**DONE, **fields}, {"models": {"unused": {}}}, now, line, REPO, asked)

    def delivered(self):
        proof.Proof.setUp(self)
        # started 12, finished 23, live 26: red at 24 while it deployed, then green 24-25
        proof.Proof.delivered(self, "done", 22, 4, C, [(1.5, 2, 1), (2, 3)])
        self.db = self.enterContext(closing(history._connect()))
        self.db.execute("UPDATE runs SET verdict='PASS', kind='task', no_review=0")
        self.db.executescript(landing_history.SCHEMA + ";" + COLUMN)
        self.at = 15
        self.passes(T1, T2)
        self.db.execute("UPDATE landing_decisions SET members='[\"done\"]', batch_size=1, run_id='done'")
        self.db.execute("INSERT INTO landing_decisions (line, decision) VALUES ('side', 'hold')")
        old = [(f"old-{n}", C) for n in range(5000)]
        self.db.executemany("INSERT INTO runs (run_id, repo, kind, verdict, merge_sha, finished_at, "
                            "live_at) VALUES (?, 'acme', 'task', 'PASS', ?, 23, 26)", old)
        self.db.executemany("INSERT INTO checks (run_id, kind, tree, exit, started_at, finished_at) "
                            "VALUES (?, 'health', ?, 0, 24, 25)", old)
        self.db.executescript("ANALYZE")
        self.connect = history._connect

    def bounded(self, limit=1000, **kw):
        db = self.connect(**kw)
        db.set_progress_handler(lambda: 1, limit)
        return db

    def test_only_the_latest_close_that_history_proves_live_nominates(self):
        self.delivered()
        with patch.object(history, "_connect", self.bounded):
            self.assertEqual(self.nominate(), (UNICODE, A, 2, Fraction(1), key()))
        self.assertEqual(self.nominate(started_at=13.0)[:3], (UNICODE, A, 2))
        for now in (25, float("inf")):
            self.assertIsNone(self.nominate(now))
        for fields in ({"verdict": "FAIL"}, {"run_id": "Done"}, {"run_id": None}, {"repo": "/tmp/other"},
                       {"repo": "acme"}, {"repo": "/tmp/\0/acme"}, {"started_at": 11.0},
                       {"started_at": 24.0}, {"finished_at": 24.0}, {"live_at": 27.0},
                       {"live_at": True}, {"merge_sha": "e" * 40}, {"health": {"command": []}},
                       {"health": {"command": "curl", "output": "502"}}, {"health_failures": 1},
                       {"health_failures": False}, {"health_failures": None}, {"deployed": "deploy"},
                       {"deployed_passed": False}, {"deployed": None, "deployed_passed": False},
                       {"deployed": "deploy", "deployed_passed": False},
                       {"deployed": [], "deployed_passed": False},
                       {"deployed": " ", "deployed_passed": True}):
            with self.subTest(fields=fields):
                self.assertIsNone(self.nominate(**fields))
        self.assertIsNone(self.nominate(asked=[key()]))
        self.assertEqual(self.nominate(asked=[key(blob=B)])[:3], (UNICODE, A, 2))

        deploys = {"health": {"command": "curl acme.example"}, "deployed": "deploy", "deployed_passed": True}
        self.db.executescript(probes(f"'deployed', '{C}', 0, 24, 25"))
        self.assertEqual(self.nominate(**deploys)[:3], (UNICODE, A, 2))
        self.assertIsNone(self.nominate())
        self.db.backup(pristine := self.enterContext(closing(sqlite3.connect(":memory:"))))
        red, green = f"'deployed', '{C}', 1, 26, 26", f"'deployed', '{C}', 0, 26.5, 27"
        # after the clock moves back, starts in order or tied across kinds recover, whatever came before
        recovery = lambda first, kind, at=24.7: probes(*(f"'{name}', '{C}', {row}" for name, row in zip(
            (first, kind, kind, first, kind),
            ("0, 26.5, 26.6", "1, 24.2, 24.4", "0, 24.5, 25.5", f"0, {at}, 24.8", "1, 25, 25.2"))))
        # which projects still nominate: one that deploys, and one only its health proves live
        for keeps, now, changes in (((), 27, (
                "UPDATE runs SET verdict='FAIL'", "UPDATE runs SET kind='seat PR'",
                "UPDATE runs SET no_review=NULL", "UPDATE runs SET broke_after_merge='health'",
                "UPDATE runs SET broke_after_merge=NULL", "UPDATE runs SET started_at=13",
                "UPDATE runs SET started_at=0", "UPDATE runs SET repo='other'",
                "UPDATE runs SET merge_sha=upper(merge_sha)", "ALTER TABLE runs DROP COLUMN kind",
                "DELETE FROM checks WHERE run_id='done'", "UPDATE checks SET exit=1",
                "UPDATE checks SET finished_at=28", f"UPDATE checks SET tree='{B}'",
                "UPDATE checks SET narrow=1 WHERE kind='health'",
                *(f"UPDATE checks SET requested_at={at} WHERE kind='health'"
                  for at in ("started_at + 0.5", "28", "'unknown'", "-1")),
                "UPDATE landing_decisions SET members='[\"done\", \"next\"]', batch_size=2",
                "INSERT INTO landing_decisions (line, decision) VALUES ('main', 'hold')",
                "UPDATE landing_decisions SET run_id='next' WHERE rowid=2",
                "UPDATE landing_decisions SET started_at=started_at-6, finished_at=finished_at-6",
                "UPDATE landing_decisions SET finished_at=23.1 WHERE rowid=2",
                "DROP INDEX ak_landing_batch_replay; CREATE INDEX ak_landing_batch_replay "
                "ON landing_decisions(started_at) WHERE " + landing_history.REPLAY,
                "INSERT INTO landing_decisions (line, tree_sha, head_sha, decision, outcome, started_at, "
                "finished_at, after_check, through_check, maintenance, run_id, members, batch_size) "
                "SELECT line, tree_sha, head_sha, decision, outcome, 17, 18, after_check, through_check, "
                "maintenance, 'next', '[\"next\"]', 1 FROM landing_decisions WHERE rowid = 2",
                probes(f"'health', '{C}', 1, 26, 26"), probes(f"'deployed', '{C}', NULL, 26, NULL"),
                *(probes(f"'{kind}', '{C}', 1, {times}") for kind in ("health", "deployed")
                  for times in ("26.5, 24.9", "22, 22.5", "24, 24.5")),
                probes(f"'health', '{C}', 1, 24, 24.5", f"'health', '{C}', 0, 23, 24"),
                # a start before the previous one, of either kind, shows the clock moved back
                *(probes(*(f"'{kind}', '{C}', {row}" for kind, row in zip((one, other, one), rows)))
                  for one, other in (("health", "deployed"), ("deployed", "health")) for rows in (
                      ("0, 25.2, 25.6", "1, 24.2, 24.4"), ("0, 25, 26.7", "0, 24.9, 25.1", "1, 25.2, 25.3"))),
                "UPDATE checks SET requested_at=26.4 WHERE exit=1",
                probes(red), probes(red, f"'deployed', '{C}', 0, 26.5, 28"),
                probes(red, f"'health', '{C}', 0, 26.5, 27"),
                probes(f"'health', '{C}', 1, 25, 26.5", f"'health', '{C}', 0, 25.5, 26"),
                probes(red, f"'deployed', '{C}', 0, 25.5, 26"),
                probes(red, green) + "; UPDATE checks SET command='exec deploy' WHERE finished_at=27",
                *(probes(f"'deployed', '{C}', 0, {timed}") for timed in ("NULL, 26", "26, NULL",
                                                                         "26, 25.5", "22, 26")),
                *(f"DROP INDEX checks_run_id; CREATE INDEX checks_run_id ON checks({key})"
                  for key in ("kind", "run_id COLLATE NOCASE")), "DROP INDEX checks_run_id")),
                # however old, a watcher still pending after one pass outlasts any later pass
                ((), 97, (probes(f"'health', '{C}', NULL, 26, NULL", f"'health', '{C}', 0, 94, 95"),)),
                (("health",), 27, ("UPDATE checks SET started_at=22, finished_at=22 WHERE kind='deployed'",
                                   "UPDATE checks SET command='curl' WHERE kind='deployed'",
                                   "DELETE FROM checks WHERE kind='deployed'")),
                (("deploys", "health"), 27, (probes(f"'health', '{B}', 1, 26, 26"),
                                             probes(f"'health', '{C}', 1, 24.2, 24.5"),
                                             recovery("health", "health"),
                                             *(probes(f"'health', '{C}', {rc}, 22, 22.5",
                                                      f"'health', '{C}', 0, 24, 25") for rc in (0, 1)),
                                             "UPDATE checks SET requested_at=started_at, narrow=0",
                                             "UPDATE checks SET requested_at=started_at - 5")),
                (("deploys",), 27, (*(probes(f"'deployed', '{C}', {rc}, 22, 22.5", green) for rc in (0, 1)),
                                    probes(f"'deployed', '{C}', 1, 24.2, 24.5"),
                                    *(recovery(first, kind, at) for at in (24.5, 24.7)
                                      for first, kind in (("health", "deployed"), ("deployed", "health"))),
                                    recovery("deployed", "deployed"), probes(red, green), probes(red, green)
                                    + "; UPDATE checks SET command='exec' WHERE finished_at=26")),
                (("deploys", "health"), 97, (
                    probes(f"'health', '{C}', 1, 26, 26", f"'health', '{C}', 0, 94, 95")
                    + "; UPDATE checks SET command='exec' WHERE finished_at=26",))):
            for change in changes:
                for project, fields, before in (("deploys", deploys, ""),
                                                ("health", {}, "DELETE FROM checks WHERE kind='deployed'; ")):
                    with self.subTest(change=change, now=now, project=project):
                        self.db.executescript(before + change)
                        chosen = self.nominate(now, **fields)
                        pristine.backup(self.db)
                        self.assertEqual(chosen,
                                         (UNICODE, A, 2, Fraction(1), key()) if project in keeps else None)
        self.assertEqual(self.nominate(**deploys)[:3], (UNICODE, A, 2))
        with patch.object(history, "_connect", side_effect=record.StopRequested):
            self.assertRaises(record.StopRequested, self.nominate)
        with patch.object(history.config, "HOME", history.config.HOME / "gone"):
            self.assertIsNone(self.nominate(**deploys))

    def test_candidate_uses_the_latest_decision_on_the_line_deliver_joined(self):
        self.delivered()
        candidate = lambda **fields: suite_care.candidate({**DONE, **fields}, {"models": {"unused": {}}}, 27)
        line, short = (deliver.merge_lock_path(DONE["delivery_origin"], to).name
                       for to in ("origin/main", "main"))
        self.db.executescript(f"UPDATE landing_decisions SET line='{short}' WHERE line='main'")
        self.assertIsNotNone(alternate := self.nominate(line=short))
        self.assertEqual(candidate(), alternate)
        self.passes(T1, T2)
        self.db.executescript(f"""UPDATE landing_decisions SET line='{line}', members='["done"]',
                                  batch_size=1, run_id='done' WHERE line='main'""")
        self.assertEqual((chosen := self.nominate(line=line))[:3], (UNICODE, A, 2))
        with patch.object(history, "_connect", self.bounded):
            self.assertEqual(candidate(), chosen)
        self.assertEqual(candidate(target="origin/main"), chosen)

        def next_hold(db, name, ticket=care_claim.ticket):
            row = ticket(db, name)
            self.assertEqual(db.execute("PRAGMA busy_timeout").fetchone(), (0,))
            self.db.executescript(f"INSERT INTO landing_decisions (line, run_id, decision) "
                                  f"VALUES ('{line}', 'next', 'hold')")
            return row
        with patch.object(care_claim, "ticket", next_hold):
            self.assertEqual(candidate(), chosen)     # the hold came after this snapshot
        self.assertIsNone(candidate())
        self.db.executescript("DELETE FROM landing_decisions WHERE run_id='next'")
        # a slow start's reds, each read once: the pass after them all still proves it live
        self.db.executescript("DELETE FROM checks WHERE run_id='done'; " + probes(
            *[f"'health', '{C}', 1, 24, 24.5"] * 500, f"'health', '{C}', 0, 24.5, 25"))
        with patch.object(history, "_connect", lambda **kw: self.bounded(250_000, **kw)):
            self.assertEqual(candidate(), chosen)
        for fields in ({"target": "dev"}, {"delivery_origin": None}, {"repo": None}, {"review": None}):
            self.assertIsNone(candidate(**fields))
        self.assertIsNone(suite_care.candidate(DONE, {}, 27))
        for error in (sqlite3.Error, sqlite3.OperationalError, RuntimeError):
            with patch.object(care_claim, "ticket", side_effect=error):
                self.assertIsNone(candidate())
        with patch.object(care_claim, "ticket", side_effect=record.StopRequested):
            self.assertRaises(record.StopRequested, candidate)
        latest = care_claim.ticket(self.db, line)
        for change in ("started_at=16", f"started_at={latest[8]}, run_id='next'",
                       "run_id='done', maintenance='[]'", "maintenance='{'"):
            self.db.executescript(f"UPDATE landing_decisions SET {change} WHERE rowid={latest[0]}")
            self.assertIsNone(candidate())

    def test_proposal_picks_highest_available_and_rechecks_after_classify(self):
        self.delivered()
        line = deliver.merge_lock_path(DONE["delivery_origin"], "origin/main").name
        ask = lambda **fields: suite_care.proposal({**DONE, **fields}, {"models": {"unused": {}}}, 27)
        report = slow({UNICODE: (A, 1000.0), "tests/Z.py": (B, 600.0), "tests/a.py": (C, 600.0)}, total=4000.0)
        with self.db:
            self.db.execute("UPDATE landing_decisions SET line=?, maintenance=? WHERE line='main'", (line, report))
        first = self.nominate(line=line)
        asked = StrEnum("Asked", {"FIRST": first[-1]})     # callable iterable still excludes keys
        second = self.nominate(line=line, asked=asked)
        self.assertEqual((second, second), (suite_maintenance.offer(self.db, line, REPO, CMD, T2, 27, "done", asked),
                                            suite_maintenance.earned(self.db, line, REPO, CMD, T2, 27, asked)))
        third, row = self.nominate(line=line, asked=[first[-1], second[-1]]), care_claim.ticket(self.db, line)
        with patch.object(history, "_connect", self.bounded):
            self.assertEqual(ask(), (row, REPO, first, None))
        self.assertFalse(care_claim._has(self.db, "care_repository"))     # read-only
        self.assertIsNone(ask(health_failures=1))
        key, child = first[-1], f"20261010-1111-maintain-{first[-1]}"
        self.assertTrue(self.claim(child, line=line, request=key, ticket=row))
        older, = self.db.execute("SELECT min(rowid) FROM landing_decisions WHERE line=?", (line,)).fetchone()
        win = lambda got, name: self.assertTrue(
            care_claim.reserve(self.db, line, got[0], got[1], got[2][-1], name, got[3]))
        mark = lambda i, r="NULL", k="NULL", c="NULL": (
            f"UPDATE landing_decisions SET care_repository={r}, care_key={k}, care_child={c} WHERE rowid={i}")
        def classify_with(reply, mutate=None):
            def end(db, got_key, got_child, now):
                self.assertEqual((got_key, got_child, now, db.in_transaction,
                                  db.execute("PRAGMA busy_timeout").fetchone()), (key, child, 27, False, (0,)))
                mutate and self.db.executescript(mutate)
                return reply
            return patch.object(care_release, "classify", end)
        for reply in (None, "other", "complete"):
            with classify_with(reply):
                self.assertIsNone(ask())
        with classify_with("unused"):
            self.assertEqual(got := ask(), (row, REPO, first, (key, child, "unused")))
        win(got, "retry-1")
        self.db.executescript(mark(older, f"'{REPO}'", f"'{key}'", f"'{child}'") + ";" + mark(row[0]))
        self.db.backup(pristine := self.enterContext(closing(sqlite3.connect(":memory:"))))
        for reply, expected in (("unused", (row, REPO, first, (key, child, "unused"))),
                                ("complete", (row, REPO, second, (key, child, "complete")))):
            with classify_with(reply):
                self.assertEqual(got := ask(), expected)
            win(got, "next-1")
            pristine.backup(self.db)
        hold = f"INSERT INTO landing_decisions (line, decision) VALUES ('{line}', 'hold')"
        spent = lambda k, c: f"INSERT INTO landing_decisions (line,decision,care_key,care_child) VALUES ('x','check','{k}','{c}')"
        moved = mark(older) + ";" + mark(row[0], f"'{REPO}'", f"'{key}'", f"'{child}'")
        for reply, sql in (
                ("unused", hold), ("unused", moved), ("unused", probes(f"'health', '{C}', 1, 26, 26")),
                ("unused", f"UPDATE landing_decisions SET started_at=started_at+0.1 WHERE rowid={row[0]}"),
                ("unused", f"UPDATE landing_decisions SET care_child='other' WHERE rowid={older}"),
                ("unused", f"UPDATE landing_decisions SET care_repository=NULL WHERE rowid={older}"),
                ("complete", mark(row[0], "'fedcba987654'", "'k'", "'c'")),
                ("complete", spent(second[-1], "c2") + ";" + spent(third[-1], "c3"))):
            with self.subTest(sql=sql), classify_with(reply, sql):
                self.assertIsNone(ask())
            pristine.backup(self.db)
        calls = count(1)
        def after_recheck(db, name, ticket=care_claim.ticket):
            found = ticket(db, name)
            next(calls) == 2 and self.db.executescript(hold)     # after post-classify snapshot opens
            return found
        with classify_with("complete", spent(second[-1], "c2")), patch.object(care_claim, "ticket", after_recheck):
            self.assertEqual(ask(), (row, REPO, third, (key, child, "complete")))
        self.assertIsNone(ask())
        pristine.backup(self.db)
        with self.db:
            self.db.execute("UPDATE landing_decisions SET care_repository=NULL WHERE rowid=?", (older,))
            self.db.executemany("INSERT INTO landing_decisions (line, decision) VALUES ('other', 'hold')", [()] * 10000)
        no_classify = patch.object(care_release, "classify", side_effect=AssertionError("unexpected"))
        with no_classify, patch.object(history, "_connect", self.bounded):
            self.assertEqual(got := ask(), (row, REPO, second, None))
        win(got, "done-2")
        self.db.executescript(f"UPDATE landing_decisions SET care_repository=NULL WHERE rowid={row[0]}")
        with no_classify:
            self.assertIsNone(ask())     # ticket permanently spent
        pristine.backup(self.db)
        for sql in ("DROP INDEX ak_care_key", "DROP INDEX ak_care_child",
                    mark(row[0], "'fedcba987654'", "'k'", "'c'"), mark(row[0], f"'{REPO}'", "'k'", "'c'")):
            self.db.executescript(sql)
            with no_classify:
                self.assertIsNone(ask())
            pristine.backup(self.db)
        for error, raises in ((RuntimeError("boom"), False), (record.StopRequested, True)):
            with patch.object(care_release, "classify", side_effect=error):
                self.assertRaises(record.StopRequested, ask) if raises else self.assertIsNone(ask())
        copy = Path(self.enterContext(tempfile.TemporaryDirectory())) / "history.db"
        self.db.execute("VACUUM INTO ?", (str(copy),))
        with patch.object(history, "path", return_value=copy), closing(sqlite3.connect(copy)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            self.assertIsNone(ask())


if __name__ == "__main__":
    unittest.main()
