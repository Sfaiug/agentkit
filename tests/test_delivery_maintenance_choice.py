"""A file earns a review by repeated suite cost or by consistently missing the delivery deadline."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fractions import Fraction
import hashlib
from itertools import count
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_delivery_slow_evidence import A, B, CMD, COLUMN, REPO, T1, T2, T3, T4, UNICODE, head, slow
from agentkit import batch_replay, care_claim, delivery_latency, landing_history, suite_maintenance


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


if __name__ == "__main__":
    unittest.main()
