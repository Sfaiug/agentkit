"""A file earns a review by repeated suite cost or by consistently missing the delivery deadline."""

from fractions import Fraction
import hashlib
import json
import sqlite3
import unittest
from unittest.mock import patch

from test_delivery_slow_evidence import A, B, CMD, COLUMN, REPO, T1, T2, T3, T4, UNICODE, head, slow
from agentkit import delivery_latency, landing_history, suite_maintenance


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
            "finished_at, after_check, through_check, maintenance) "
            "VALUES ('main', ?, ?, 'check', 'pass', ?, ?, 0, ?, ?)",
            (tree, head(tree), self.at - 1, self.at, pieces, report))

    def choice(self, tree=T3, until=100, asked=()):
        return suite_maintenance.earned(self.db, "main", REPO, CMD, tree, until, asked)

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
