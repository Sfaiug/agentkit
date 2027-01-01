"""A receipt sums what its seat's own turns and its done checks used from the owner's request to
the done, whatever the seat was called or talked in meanwhile."""

from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
import test_delivery_intent_link as link
from agentkit import config, done_check, hand_in, harness, history, seat_tokens, worker
from agentkit.harness import claude

KINDS = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")


class SeatUsage(Sandbox):
    said = link.DeliveryIntentLink.said
    done = link.DeliveryIntentLink.done

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(done_check.staffing, "collect_usage", return_value={}))
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        self.seat("fix-api", "a", 5)

    def seat(self, name, conversation, created):
        config.save_session(self.cfg, name, "opus", ["opus"], {
            "cwd": "/acme", "conversation": conversation, "id_source": harness.LAUNCHER,
            "created": created})

    def used(self, conversation, at, tokens):
        """A usage line of `tokens` in that conversation, read as a tick does."""
        path = claude.transcript_path({"cwd": "/acme"}, conversation)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as out:
            print(json.dumps({"type": "assistant", "timestamp": at, "message": {
                "id": f"{conversation}-{at}", "role": "assistant", "content": [],
                "usage": {"input_tokens": tokens}}}), file=out)
        seat_tokens.read(0, at)

    def check(self, name, at, models, *, gap=False, code=None):
        """`ak orch check` ending `at`, its turn reporting `models`' counts; with `code` 2 no turn ends in its done."""
        def turn(_cfg, _model, _ask, _workspace, out, **_kw):
            out.mkdir()
            (out / "events.jsonl").write_text(json.dumps({"type": "result", "modelUsage": {
                model: dict(zip(KINDS, counts)) for model, counts in models.items()}}) + "\n")
            os.utime(out / "events.jsonl", (at, at))     # it ended then, within the done's span
            (out / "account").write_text("second")
            found = [{"kind": "finding", "path": "owner/1.md", "line": 1, "what": "No receipts",
                      "why": "Asked for", "evidence": {"quote": "continue"}}] if gap else []
            hand_in.write(out / hand_in.FILE, [{"kind": "turn", "role": "reviewer-scratch"},
                                               *found, *[{"kind": "done"}] * (code is None)])

        with patch.object(done_check.time, "time", return_value=at), \
                patch.object(worker, "turn", turn), \
                patch.object(done_check.asks, "listed", return_value=[]), \
                patch.object(done_check.asks, "again", return_value=(None, [], [])), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(done_check.check(*config.followed_session(name))[0], code or int(gap))


class DeliveryIntentUsage(SeatUsage):
    def usage(self):
        return [(used["orchestrator"]["reported_tokens"], *map(used["checker"].get, ("reported_tokens", "turn_tokens")))
                for used in (receipt["usage"] for receipt in history.delivery_receipts(0, 1000))]

    def test_a_done_sums_its_seats_turns_and_checks_across_a_rename_and_a_new_conversation(self):
        self.seat("parser", "other", 6)
        first = self.said("a", 10)
        self.used("a", 15, 200)
        self.check("fix-api", 16, {"lead": (6, 0, 0, 0)})
        self.done(20)
        self.said("a", 100)
        self.used("a", 110, 300)
        self.used("other", 120, 50)
        config.rename_session("fix-api", "receipts")
        config.update_session("receipts", conversation="b", left=[first])
        self.said("b", 140)
        self.used("b", 150, 700)
        self.check("receipts", 160, {"lead": (10, 20, 30, 40), "helper": (0, 0, 0, 300)}, gap=True)
        self.check("receipts", 170, {"lead": (0, 0, 0, 7)}, code=2)
        self.check("fix-api", 180, {"lead": (500, 0, 0, 0)})
        self.ended("built", owner="receipts", started_at=190, merged=True)
        self.done(200)
        self.said("b", 210)
        self.used("b", 215, 400)
        self.ended("again", owner="receipts", started_at=216, merged=True)
        self.done(220)
        # the gap was weighed too; the check that came to nothing was paid for, and its turn alone
        # says so; and no check is not one that used nothing
        first, *later = known = [(200, 6, 6), (1000, 1300, 1307), (400, None, None)]
        self.assertEqual(self.usage(), known)
        history.done("other", 1200, 1100)     # naming no seat, it takes nothing from an earlier one
        self.assertEqual(self.usage(), known)

        def write(sql, *values):
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute(sql, values)

        # in a history begun before seats were recorded, a row of the first intent's time that names
        # none may be its own, so what it is part of is unknown, and nothing else
        for table, row, unknown in (("seat_usage", "(at, tokens) VALUES (12, 50), (120, 50)", (None, 6, 6)),
                                    ("seat_usage", "(at, tokens, role) VALUES (12, 50, 'reviewer')", (200, 6, None)),
                                    ("done_checks", "(at, input) VALUES (12, 50), (120, 50)", (200, None, 6))):
            write(f"INSERT INTO {table} {row}")
            self.assertEqual(self.usage(), [unknown, *later])
            write(f"DELETE FROM {table} WHERE seat IS NULL")
        # a count that is no whole number leaves its own sum unknown, and no other
        for bad in (12.5, "unknown", b"\xff"):
            write("UPDATE seat_usage SET tokens = ? WHERE at = 150", bad)
            write("UPDATE done_checks SET input = ? WHERE at = 180", bad)
            self.assertEqual(self.usage(), [first, (None, None, 1307), later[1]])
        # absurd counts are summed to the last digit
        huge = 2 ** 62 + 1
        write("UPDATE seat_usage SET tokens = ?", huge)
        write("UPDATE done_checks SET input = ?, output = ?", huge, huge)
        self.assertEqual(self.usage(), [(huge, 2 * huge, huge), (2 * huge, 4 * huge + 100, 6 * huge),
                                        (huge, None, None)])

    def test_a_usage_row_that_grows_keeps_the_seat_it_was_first_filed_under(self):
        self.used("a", 15, 200)
        self.seat("fix-api", "a", 9)
        self.used("a", 15, 300)
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT tokens, seat FROM seat_usage").fetchall(), [(300, 5)])

    def test_a_report_or_a_created_ak_cannot_read_costs_no_row(self):
        config.update_session("fix-api", created="soon")
        self.said("a", 10)
        self.used("a", 15, 200)
        self.check("fix-api", 16, {"lead": (2 ** 63, 0, 0, 0)})
        self.done(20)
        with closing(sqlite3.connect(history.path())) as db:
            self.assertEqual(db.execute("SELECT gaps, checker, input, cache_write, cache_read, output, "
                                        "seat FROM done_checks").fetchall(),
                             [(0, "opus", None, None, None, None, None)])
            self.assertEqual(db.execute("SELECT tokens, seat FROM seat_usage").fetchall(), [(200, None)])
            self.assertEqual(db.execute("SELECT at, seat FROM dones").fetchall(), [(20, None)])
        self.assertEqual(self.usage(), [(None, None, None)])


class FinalCheckInThePrices(SeatUsage):
    def rows(self):
        with closing(sqlite3.connect(history.path())) as db:
            return [(event.split(":")[0], *row)
                    for event, *row in db.execute(
                        "SELECT event, model, at, tokens, account, input, cache_write, "
                        "cache_read, output, orchestrator, effort, seat, role FROM seat_usage "
                        "ORDER BY model")]

    def test_each_turn_of_a_final_check_is_kept_once_as_its_seats_reviewing(self):
        self.said("a", 10)
        self.check("fix-api", 160, {"lead": (10, 20, 30, 40), "helper": (0, 0, 0, 300)})
        self.assertEqual(self.rows(), [
            ("claude", "helper", 160, 300, "second", 0, 0, 0, 300, "opus", "xhigh", 5, "reviewer"),
            ("claude", "lead", 160, 100, "second", 10, 20, 30, 40, "opus", "xhigh", 5, "reviewer")])
        self.check("fix-api", 170, {"bad": (2 ** 63, 0, 0, 0), "lead": (1, 0, 0, 0)})
        self.assertIn("WARN history", (config.HOME / "history.log").read_text())
        out = self.root / "turn"
        out.mkdir()
        (out / "events.jsonl").write_text(json.dumps({"type": "result", "modelUsage": {
            "lead": dict(zip(KINDS, (1, 0, 0, 0)))}}) + "\n")
        for _ in range(2):
            seat_tokens.checked(self.cfg, config.resolved_record("fix-api"), "opus", out)
        self.assertEqual([row[1] for row in self.rows()], ["helper", "lead", "lead", "lead"])


if __name__ == "__main__":
    unittest.main()
