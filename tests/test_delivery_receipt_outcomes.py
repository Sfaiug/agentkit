"""A done keeps all its attempts, including those that cannot prove a delivery."""

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import history


class DeliveryReceipts(Sandbox):
    def attempt(self, run_id, state="pass", *, change=None, **fields):
        history.start_run(run_id, repo="acme", started_at=2, change=change)
        history.update_run(run_id, final_state=state, finished_at=5, **fields)

    def test_retries_and_pieces_count_each_run_once_and_take_the_last_pass_to_go_live(self):
        self.attempt("first", "fail", change="api", live_at=30)
        self.attempt("retry", change="api", live_at=25)
        self.attempt("parser", live_at=9)
        history.done("seat:a", 10, 0, ["first", "retry", "retry", "parser"])
        receipt, = history.delivery_receipts(10, 10)
        runs = receipt["runs"]
        self.assertEqual(set(runs), {"first", "retry", "parser"})
        self.assertEqual(runs["first"]["final_state"], "fail")
        self.assertEqual(runs["first"]["change"], runs["retry"]["change"])
        self.assertEqual(runs["retry"], {"final_state": "pass", "finished_at": 5, "change": "api",
                                         "merge_sha": None, "changed_lines": None, "merged": True, "live_at": 25,
                                         "executor_tokens": None, "reviewer_tokens": None,
                                         "turn_usage": [], "reviews": []})
        self.assertEqual(runs["parser"]["change"], "parser")
        self.assertEqual(receipt["live_at"], 25)

    def test_merge_evidence_alone_does_not_confirm_a_pass(self):
        self.attempt("live", live_at=9)
        self.attempt("sha", merge_sha="abc123")
        self.attempt("empty", changed_lines=0)
        self.attempt("open")
        history.done("seat:a", 10, 1, ["live", "sha", "empty", "open"])
        receipt, = history.delivery_receipts(0, 10)
        self.assertEqual({name for name, run in receipt["runs"].items() if run["merged"]},
                         {"live", "sha", "empty"})
        for name in ("open", "empty", "sha"):
            self.assertIsNone(receipt["live_at"])
            history.update_run(name, live_at=12)
            receipt, = history.delivery_receipts(0, 10)
        self.assertEqual(receipt["live_at"], 12)

    def test_a_missing_unfinished_or_unknown_attempt_prevents_verification(self):
        self.attempt("live", live_at=9)
        history.done("seat:a", 10, 1, ["live", "other"])
        receipt, = history.delivery_receipts(0, 10)
        self.assertIsNone(receipt["live_at"])
        self.assertIsNone(receipt["runs"]["other"]["final_state"])
        self.assertEqual(receipt["runs"]["other"]["change"], "other")
        history.start_run("other", repo="acme", started_at=3)
        for state, end in (("fail", None), ("running", 7), (history.UNKNOWN, 7), (None, 7), ("novel", 7)):
            with self.subTest(state=state):
                history.update_run("other", final_state=state, finished_at=end)
                self.assertIsNone(history.delivery_receipts(0, 10)[0]["live_at"])
        history.finish_run("other", final_state="stopped", finished_at=7)
        self.assertEqual(history.delivery_receipts(0, 10)[0]["live_at"], 9)

    def test_exact_conversation_and_completion_within_inclusive_bounds(self):
        self.attempt("live", live_at=9)
        self.attempt("error", "error", live_at=8)
        history.done("seat:a", 9, 1, ["error"])
        history.done("seat:a", 10, 1, ["live"])
        history.done("seat:b", 10, 2, ["error"])
        history.done("seat:a", 10.01, 10)
        history.done("seat:a", 11, None, ["live"])
        history.done("seat:a", 12, 11)
        receipts = history.delivery_receipts(10, 11)
        self.assertCountEqual([(r["conversation"], r["began"], r["at"], set(r["runs"]), r["live_at"])
                               for r in receipts],
                              [("seat:a", 1, 10, {"live"}, 9), ("seat:b", 2, 10, {"error"}, None),
                               ("seat:a", 10, 10.01, set(), None), ("seat:a", None, 11, {"live"}, None)])

    def test_unidentified_conversations_keep_attempts_without_proving_delivery(self):
        self.attempt("live", live_at=9)
        for conversation in (None, "", " "):
            history.done(conversation, 10, 1, ["live"])
        history.done(" ", 11, 1, ["live", "missing"])
        receipts = history.delivery_receipts(0, 11)
        self.assertCountEqual([(r["conversation"], r["at"], set(r["runs"]), r["live_at"]) for r in receipts],
                              [(None, 10, {"live"}, None), ("", 10, {"live"}, None),
                               (" ", 10, {"live"}, None), (" ", 11, {"live", "missing"}, None)])

    def test_reading_an_old_history_does_not_add_links(self):
        self.assertIsNone(history.delivery_receipts(0, 20))
        with closing(sqlite3.connect(history.path())) as db:
            db.execute(history.DONES_SCHEMA)
            db.execute("INSERT INTO dones VALUES ('seat:a', 10, 1)")
            db.commit()
            old = {"conversation": "seat:a", "began": 1, "at": 10, "runs": {}, "live_at": None,
                   "usage": {role: {"reported_tokens": None, "reporting_runs": 0, "linked_runs": 0}
                             for role in ("executor", "reviewer")}}
            self.assertEqual(history.delivery_receipts(0, 20), [old])
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='done_runs'").fetchone())
        self.attempt("live", live_at=15)
        history.done("seat:a", 20, 11, ["live"])
        before, after = history.delivery_receipts(0, 20)
        self.assertEqual(before, old)
        self.assertEqual(after["live_at"], 15)

    def test_a_commit_between_reads_is_visible_only_to_the_next_query(self):
        self.attempt("live", live_at=9)
        history.done("seat:a", 10, 1, ["live"])
        reader = history._connect(readonly=True)
        with closing(sqlite3.connect(history.path())) as writer:
            reads = 0

            def commit_between_reads(sql):
                nonlocal reads
                if sql.startswith("SELECT"):
                    reads += 1
                    if reads == 2:
                        with writer:
                            writer.execute("UPDATE dones SET began=2")
                            writer.execute("UPDATE runs SET live_at=12, reviewer_tokens=3")
                            writer.execute("INSERT INTO turn_usage (run_id, turn, role, input) "
                                           "VALUES ('live', 'review', 'reviewer', 3)")

            reader.set_trace_callback(commit_between_reads)
            with patch.object(history, "_connect", return_value=reader) as connect:
                during, = history.delivery_receipts(0, 10)
            connect.assert_called_once_with(readonly=True)
        after, = history.delivery_receipts(0, 10)
        self.assertEqual((during["began"], during["live_at"]), (1, 9))
        self.assertEqual((after["began"], after["live_at"]), (2, 12))
        self.assertIsNone(during["usage"]["reviewer"]["reported_tokens"])
        self.assertEqual(during["runs"]["live"]["turn_usage"], [])
        self.assertEqual(after["usage"]["reviewer"]["reported_tokens"], 3)
        self.assertEqual(after["runs"]["live"]["turn_usage"][0]["input"], 3)


if __name__ == "__main__":
    unittest.main()
