"""A file earns a review by repeated suite cost or by consistently missing the delivery deadline."""

from fractions import Fraction
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch

from test_delivery_slow_evidence import A, B, CMD, COLUMN, REPO, T1, T2, T3, T4, UNICODE, head, slow
from agentkit import batch_replay, delivery_latency, landing_history, suite_maintenance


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
