"""A line's frozen holds and checks replay what waiting at one ready count saved, from completed
waits alone."""

import json
from pathlib import Path
import statistics
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import batch_replay, round_tests

M = 60
NOW = 2_000_000_000
T = NOW - 86400


def hold(at, *names, until=None, landed=()):
    return "hold", json.dumps([*landed, *names]), len(names), at, at if until is None else until, None


def check(at, *names, took=20 * M, outcome="pass", landed=()):
    return "check", json.dumps([*landed, *names]), len(names), at, at + took, outcome


OPEN = check(T, "earlier")
ALONE = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a")]


def estimate(rows, ready=1, now=NOW):
    return batch_replay.estimate(rows, ready, now)


class BatchWindow(unittest.TestCase):
    def test_one_arrival_two_minutes_into_a_twenty_minute_suite_saves_sixteen_minutes(self):
        joined = [OPEN, hold(T + 30 * M, "a"), hold(T + 32 * M, "a", "b"),
                  check(T + 32 * M, "a", "b")]
        self.assertEqual(estimate(joined), {
            "sample_size": 1, "typical_check_seconds": 20 * M, "gross_saved_seconds": 16 * M,
            "spread_seconds": None, "median_wait_seconds": 2 * M, "joined": 1,
            "failed_batches": 0})
        self.assertEqual(estimate(ALONE)["gross_saved_seconds"], -2 * M)
        both = estimate([*joined, hold(T + 60 * M, "c"), check(T + 62 * M, "c")])
        self.assertEqual((both["sample_size"], both["gross_saved_seconds"], both["joined"]),
                         (2, 7 * M, 1))
        self.assertAlmostEqual(both["spread_seconds"], statistics.stdev([16 * M, -2 * M]))

    def test_each_ready_count_waits_from_its_own_earliest_hold(self):
        # A landed run ahead of the batch is no member of it; the one-change wait before the
        # second change arrived is no part of the two-change wait.
        rows = [OPEN, hold(T + 30 * M, "a", landed=["x"]), hold(T + 35 * M, "a", "b", landed=["x"]),
                check(T + 40 * M, "a", "b", "c", landed=["x"])]
        self.assertEqual([(result["median_wait_seconds"], result["gross_saved_seconds"])
                          for result in (estimate(rows, 1), estimate(rows, 2))],
                         [(10 * M, 2 * 10 * M - 10 * M), (5 * M, 15 * M - 2 * 5 * M)])
        self.assertIsNone(estimate(rows, 3))

    def test_repeated_polls_of_a_batch_wait_from_the_first(self):
        rows = [OPEN, hold(T + 30 * M, "a", until=T + 31 * M),
                hold(T + 32 * M, "a", until=T + 33 * M), check(T + 34 * M, "a")]
        self.assertEqual(estimate(rows)["median_wait_seconds"], 4 * M)

    def test_holds_before_the_first_check_have_no_known_start(self):
        self.assertIsNone(estimate(ALONE[1:]))
        self.assertEqual(estimate(ALONE)["sample_size"], 1)

    def test_times_out_of_order_drop_their_interval_alone(self):
        after = [hold(T + 90 * M, "z"), check(T + 93 * M, "z")]
        for interval in (
                [hold(T - M, "a"), check(T + 32 * M, "a")],     # before the opening check
                [hold(T + 30 * M, "a", until=T + 33 * M), check(T + 32 * M, "a")],
                [hold(T + 30 * M, "a"), check(T + 25 * M, "a")],
                [hold(T + 30 * M, "a"), check(T + 32 * M, "a", took=-M)]):
            with self.subTest(interval=interval):
                result = estimate([OPEN, *interval, *after])
                self.assertEqual((result["sample_size"], result["median_wait_seconds"]), (1, 3 * M))

    def test_a_batch_that_is_no_growing_prefix_drops_its_interval(self):
        for interval in (
                [hold(T + 30 * M, "a", "b"), hold(T + 31 * M, "a"), check(T + 32 * M, "a", "b")],
                [hold(T + 30 * M, "a"), hold(T + 31 * M, "b", "a"), check(T + 32 * M, "b", "a")],
                [hold(T + 30 * M, "a"), check(T + 32 * M, "b")]):
            with self.subTest(interval=interval):
                self.assertIsNone(estimate([OPEN, *interval]))

    def test_members_that_are_not_distinct_run_names_drop_their_interval(self):
        for members, size in (('["a"', 1), ('{"a": 1}', 1), ('"a"', 1), (None, 1), ("[" * 10**5, 1),
                              ('["a", "a"]', 2), ('["a", ""]', 2), ('["a", 3]', 2), ('["a"]', 2),
                              ('["a"]', 0), ('["a"]', "1")):
            for at in (1, 2):   # the hold, then the closing check
                rows = list(ALONE)
                decision, _, _, *times = rows[at]
                rows[at] = decision, members, size, *times
                with self.subTest(members=members[:9] if members else members, size=size, at=at):
                    self.assertIsNone(estimate(rows))

    def test_only_the_last_two_weeks_count(self):
        finished = T + 52 * M
        self.assertEqual(estimate(ALONE, now=finished)["sample_size"], 1)
        self.assertIsNone(estimate(ALONE, now=finished - 1))
        self.assertEqual(estimate(ALONE, now=T + round_tests.WINDOW)["sample_size"], 1)
        self.assertIsNone(estimate(ALONE, now=T + round_tests.WINDOW + 1))

    def test_only_the_last_rows_count_unreadable_ones_too(self):
        unreadable = "check", None, None, None, None, None
        rows = ALONE + [unreadable] * (batch_replay.LIMIT - len(ALONE))
        self.assertEqual(estimate(rows)["sample_size"], 1)
        self.assertIsNone(estimate([*rows, unreadable]))

    def test_a_failed_batch_counts_and_an_interrupted_one_does_not(self):
        failed = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a", took=5 * M, outcome="fail")]
        result = estimate(failed)
        self.assertEqual((result["failed_batches"], result["typical_check_seconds"]), (1, 20 * M))
        # Without a passing check to measure the suite by, the saving is unknown.
        self.assertIsNone(estimate([check(T, "earlier", outcome="fail"), *failed[1:]]))
        for outcome in (None, "short", "over"):
            with self.subTest(outcome=outcome):
                ended = [OPEN, hold(T + 30 * M, "a"), check(T + 32 * M, "a", outcome=outcome)]
                self.assertIsNone(estimate(ended))
                # It still closes its interval and opens the next.
                result = estimate([*ended, hold(T + 60 * M, "b"), check(T + 61 * M, "b")])
                self.assertEqual((result["sample_size"], result["median_wait_seconds"]), (1, M))


if __name__ == "__main__":
    unittest.main()
