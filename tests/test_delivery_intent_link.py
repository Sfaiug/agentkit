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

    def test_a_selected_copy_with_no_owner_message_through_done_leaves_the_start_unknown(self):
        config.update_session("fix-api", conversation="b",
                              left=[self.said("a", 10, cwd="/old"), self.said("a", 70)])
        self.said("b", 30)
        self.ended("run", owner="fix-api", started_at=40)
        self.done(60)
        self.assertEqual(self.receipts(), ([("claude:b", 60, None)], []))

    def test_a_conversation_ak_moved_it_to_keeps_the_start_and_an_unreadable_one_does_not(self):
        left = [self.said("a", 10), self.said("b", 20)]
        moved = harness.load("claude").receipt(self.said("c"), "c", "continue")
        config.seat_file("input", "fix-api").write_text(json.dumps(moved) + "\n")
        self.said("c", 30)      # ak's line
        config.update_session("fix-api", conversation="c", left=left)
        self.ended("run", owner="fix-api", started_at=15, merged=True)
        self.done(40)
        self.assertEqual(self.receipts(), ([("claude:c", 40, 10)], [("claude:c", 40, "run")]))
        path = claude.transcript_path(left[1], "b")
        whole = claude.transcript_path(left[1], "c").read_text()     # ak's line, then an answer
        ours = whole + json.dumps({"type": "assistant", "timestamp": 31, "message": {
            "role": "assistant", "content": [{"type": "text", "text": "Working on it"}]}}) + "\n"
        summary = json.dumps({"type": "user", "isCompactSummary": True, "timestamp": 30,
                              "message": {"role": "user", "content": "Where it stood"}}) + "\n"
        path.write_text(ours.replace(whole, summary))
        self.said("c", 50)
        self.ended("run-55", owner="fix-api", started_at=55, merged=True)
        self.done(55)
        self.assertEqual(self.receipts()[0][-1], ("claude:c", 55, 50))
        undated = whole.replace("30", "null")
        for at, damage in ((60, lambda: path.write_text("{\n")),
                           (62, lambda: path.write_text(ours.replace(whole, undated))),
                           (63, lambda: path.write_text(ours.replace(whole, ""))),
                           (64, lambda: path.write_text(whole[:-2] + "\n" + ours)),
                           (70, path.unlink)):
            damage()
            self.said("c", at - 1)
            self.ended(f"run-{at}", owner="fix-api", started_at=at, merged=True)
            self.done(at)
            self.assertEqual(self.receipts()[0][-1], ("claude:c", at, None))

    def test_a_first_word_at_time_zero_starts_the_delivery(self):
        self.said("a", 0)
        with patch.object(history, "last_done", lambda _conversation: (None, 0, None)):
            self.done(30)
        self.assertEqual(self.receipts(), ([("claude:a", 30, 0)], []))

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
        self.assertEqual(self.receipts(), ([("claude:a", 20, None), ("claude:b", 40, 30)],
                                           [("claude:b", 40, "after")]))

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
