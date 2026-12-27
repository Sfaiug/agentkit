"""A delivery links the runs since the owner's first request across the seat's conversations.
Only the conversation that finishes it gets the receipt."""

from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, harness, history, notify
from agentkit.harness import claude


class DeliveryIntentLink(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {
            "cwd": "/acme", "conversation": "a", "id_source": harness.LAUNCHER})

    def said(self, conversation, *times, cwd="/acme"):
        record = {"harness": "claude", "conversation": conversation, "cwd": cwd}
        path = claude.transcript_path(record, conversation)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            for at in times:
                print(json.dumps({"type": "user", "timestamp": at,
                                  "message": {"role": "user", "content": "continue"}}), file=out)
        return record

    def done(self, at):
        with notify.session_lock("fix-api") as name:
            notify._intent(name, at)

    def receipts(self):
        with closing(sqlite3.connect(history.path())) as db:
            return (db.execute("SELECT conversation, at, began FROM dones ORDER BY at").fetchall(),
                    db.execute("SELECT conversation, at, run_id FROM done_runs ORDER BY run_id").fetchall())

    def test_only_the_last_copy_counts_and_both_attempts_follow_the_rename(self):
        first = self.said("a", 10, 20)
        self.done(20)
        receipt = harness.load("claude").receipt(first, "a", "continue")
        config.seat_file("input", "fix-api").write_text(json.dumps(receipt) + "\n")
        self.said("a", 25, 30)     # ak's line, then the owner's identical one
        self.ended("before", owner="fix-api", started_at=29)
        self.ended("first", owner="fix-api", started_at=30, finished_at=40, state="fail")
        config.update_session("fix-api", conversation="b", left=[self.said("a", 22, cwd="/old"), first])
        config.rename_session("fix-api", "parser")
        self.said("b", 50)
        self.ended("retry", owner="parser", started_at=60, finished_at=60, merged=True)
        self.ended("after", owner="parser", started_at=61)
        self.done(60)
        self.assertEqual(self.receipts(), ([("claude:a", 20, 10), ("claude:b", 60, 30)],
                                           [("claude:b", 60, "first"), ("claude:b", 60, "retry")]))

    def test_unchanged_work_still_bounds_the_next_delivery_back_in_the_first_conversation(self):
        history.done("claude:b", 5, 1, work="older")
        first = self.said("a", 10, 30, 50)
        self.done(20)
        second = self.said("b", 1, 25)
        config.update_session("fix-api", conversation="b", left=[first])
        self.done(40)
        config.update_session("fix-api", conversation="a", left=[first, second])
        self.ended("new", owner="fix-api", started_at=51, merged=True)
        self.done(60)
        self.assertEqual(self.receipts(), ([("claude:b", 5, 1), ("claude:a", 20, 10),
                                            ("claude:b", 40, None), ("claude:a", 60, 50)],
                                           [("claude:a", 60, "new")]))

    def test_a_request_before_kept_history_leaves_only_the_first_start_unknown(self):
        with closing(sqlite3.connect(history.path())) as db, db:
            db.execute(history.KEPT_SCHEMA)
            db.execute("INSERT INTO kept (since) VALUES (20)")
        config.update_session("fix-api", conversation="b", left=[self.said("a", 10, 55)])
        self.said("b", 30, 45)
        self.done(40)
        self.ended("new", owner="fix-api", started_at=45, merged=True)
        self.done(60)
        self.assertEqual(self.receipts(), ([("claude:b", 40, None), ("claude:b", 60, 45)],
                                           [("claude:b", 60, "new")]))

    def test_a_conversation_ak_moved_it_to_keeps_the_start_and_an_unreadable_one_does_not(self):
        first, second = self.said("a", 10), self.said("b")
        config.update_session("fix-api", conversation="b", left=[first])
        receipt = harness.load("claude").receipt(second, "b", "continue")
        config.seat_file("input", "fix-api").write_text(json.dumps(receipt) + "\n")
        self.said("b", 30)      # ak's line: the owner wrote nothing here
        self.ended("run", owner="fix-api", started_at=20, merged=True)
        self.done(40)
        self.said("b", 50)
        kept = claude.transcript_path(first, "a")
        kept.unlink()
        kept.mkdir()            # a record that is there and cannot be read
        self.ended("next", owner="fix-api", started_at=55, merged=True)
        self.done(60)
        self.assertEqual(self.receipts(), ([("claude:b", 40, 10), ("claude:b", 60, None)],
                                           [("claude:b", 40, "run")]))

    def done_during_change(self, at, **fields):
        read = notify.conversation_of

        def change(name, **kwargs):
            seat = read(name, **kwargs)
            if seat[3] == "a":
                config.update_session(name, **fields)
            return seat

        with patch.object(notify, "conversation_of", change):
            self.done(at)

    def test_a_clear_during_done_keeps_the_boundary_on_the_finishing_conversation(self):
        first = self.said("a", 10)
        self.ended("before", owner="fix-api", started_at=15)
        self.done_during_change(20, conversation="b", left=[first])
        self.said("b", 30)
        self.ended("after", owner="fix-api", started_at=35, merged=True)
        self.done(40)
        self.assertEqual(self.receipts(), ([("claude:a", 20, 10), ("claude:b", 40, 30)],
                                           [("claude:b", 40, "after"), ("claude:a", 20, "before")]))

    def test_losing_the_finishing_conversation_leaves_a_boundary_even_with_no_others(self):
        self.said("a", 50)
        self.ended("earlier", owner="fix-api", started_at=15)
        config.update_session("fix-api", left=[self.said("prior", 10)])
        self.done_during_change(60, conversation=None)
        config.update_session("fix-api", conversation="a", left=[])
        self.done_during_change(70, conversation=None)
        self.assertEqual(self.receipts(), ([("claude:a", 60, None), ("claude:a", 70, None)], []))

    def test_no_current_conversation_leaves_no_receipt_on_an_old_one(self):
        first = self.said("a", 10)
        self.done(20)
        config.update_session("fix-api", conversation=None, left=[first])
        self.done(40)
        self.assertEqual(self.receipts(), ([("claude:a", 20, 10)], []))


if __name__ == "__main__":
    unittest.main()
