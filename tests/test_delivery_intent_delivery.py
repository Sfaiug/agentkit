"""A delivery counts what each attempt reported and keeps the evidence for individual turns."""

from contextlib import closing
import sqlite3
import unittest

from fixtures.sandbox import Sandbox
from agentkit import history


class DeliveryUsage(Sandbox):
    def test_failed_attempt_and_delivery_each_contribute_once_per_receipt(self):
        history.start_run("first", repo="acme", change="api")
        history.update_run("first", final_state="fail", finished_at=4, executor_tokens=17)
        history.start_run("retry", repo="acme", change="api")
        history.update_run("retry", final_state="pass", finished_at=8, live_at=9,
                           executor_tokens=23, reviewer_tokens=5)
        history.done("seat:a", 10, 1, ["first", "retry", "retry"])
        history.done("seat:b", 10, 1, ["first", "missing"])
        a, b = sorted(history.delivery_receipts(10, 10), key=lambda r: r["conversation"])
        self.assertEqual(a["live_at"], 9)
        self.assertEqual(a["usage"], {
            "executor": {"reported_tokens": 40, "reporting_runs": 2, "linked_runs": 2},
            "reviewer": {"reported_tokens": 5, "reporting_runs": 1, "linked_runs": 2}})
        self.assertEqual(b["usage"], {
            "executor": {"reported_tokens": 17, "reporting_runs": 1, "linked_runs": 2},
            "reviewer": {"reported_tokens": None, "reporting_runs": 0, "linked_runs": 2}})

    def test_handovers_keep_each_model_and_only_the_same_runs_reviewer_path_matches(self):
        for run in ("first", "retry"):
            history.start_run(run, repo="acme", reviewer="assigned")
        history.update_run("retry", executor_tokens=20, reviewer_tokens=7, reviewer_effort="high")
        history.done("seat:a", 10, 1, ["first", "retry", "retry"])
        for path, harness, model, effort in (("review-1", "east", "alpha", "low"),
                                             ("review-2", "west", "beta", None)):
            history.record_review("retry", path, harness=harness, model=model, effort=effort,
                                  blocking=0, followup=0, note=0, round=1, verdict="PASS")
        turns = [("first", "review-2", "reviewer", "alpha", 3),
                 ("retry", "build", "executor", "old", 10),
                 ("retry", "build", "executor", None, 4),
                 ("retry", "review-2", "executor", "new", 6),
                 ("retry", "review-1", "reviewer", "alpha-1", 7)]
        with closing(sqlite3.connect(history.path())) as db, db:
            db.executemany("INSERT INTO turn_usage (run_id, turn, role, model, input) VALUES (?,?,?,?,?)",
                           turns)
        receipt, = history.delivery_receipts(10, 10)
        self.assertEqual(receipt["usage"]["executor"]["reported_tokens"], 20)
        self.assertEqual(receipt["usage"]["reviewer"],
                         {"reported_tokens": 7, "reporting_runs": 1, "linked_runs": 2})
        for run_id, run in receipt["runs"].items():
            self.assertCountEqual([(t["run_id"], t["turn"], t["role"], t["model"], t["input"])
                                   for t in run["turn_usage"]], [t for t in turns if t[0] == run_id])
        self.assertCountEqual(receipt["runs"]["retry"]["reviews"], [
            {"run_id": "retry", "review_id": "review-1", "harness": "east", "model": "alpha",
             "effort": "low", "usage_matched": True},
            {"run_id": "retry", "review_id": "review-2", "harness": "west", "model": "beta",
             "effort": None, "usage_matched": False}])

    def test_old_review_without_a_comparable_turn_keeps_its_identity(self):
        history.start_run("old", repo="acme", reviewer="assigned")
        history.done("seat:a", 10, 1, ["old"])
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP TABLE reviews")
            db.execute(history.REVIEWS_SCHEMA)
            db.execute("INSERT INTO reviews (run_id, harness, model) VALUES ('old', 'west', 'beta')")
        receipt, = history.delivery_receipts(0, 10)
        self.assertEqual(receipt["runs"]["old"]["reviews"], [
            {"run_id": "old", "review_id": None, "harness": "west", "model": "beta",
             "effort": None, "usage_matched": None}])

    def test_old_totals_distinguish_zero_from_no_report_without_turn_tables(self):
        history.start_run("old", repo="acme", executor="assigned", reviewer="assigned")
        history.update_run("old", executor_tokens=0, reviewer_seconds=5)
        history.done("seat:a", 10, 1, ["old"])
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute("DROP TABLE turn_usage")
            db.execute("DROP TABLE reviews")
        receipt, = history.delivery_receipts(0, 10)
        self.assertEqual(receipt["usage"], {
            "executor": {"reported_tokens": 0, "reporting_runs": 1, "linked_runs": 1},
            "reviewer": {"reported_tokens": None, "reporting_runs": 0, "linked_runs": 1}})
        self.assertEqual(receipt["runs"]["old"]["turn_usage"], [])
        self.assertEqual(receipt["runs"]["old"]["reviews"], [])


if __name__ == "__main__":
    unittest.main()
