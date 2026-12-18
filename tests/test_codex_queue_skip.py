"""Codex launch receipts record explicit Ctrl+] skips of a single visible blue queued question."""
import fcntl, json, os, sys, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, watch
from agentkit.harness import codex, codex_skip

SEAT = "fix-api"
Q_SHAPE, Q_COLOR, Q_OTHER = codex.question_id("call-1", 0), codex.question_id("call-1", 1), codex.question_id("call-2", 0)
FULL = ["• Queued follow-up inputs ", "  \x1b[2m1 of 2\x1b[0m   ", "  \x1b[38;5;75mWhich shape?\x1b[39m   ", "    ",
        "  \x1b[1;7m› 1. Circle    \x1b[0m  ", "    2. Square   ", "    3. Other   ", "   ",
        "  \x1b[1menter\x1b[0m submit   \x1b[1m^]\x1b[0m skip   \x1b[1mshift+→\x1b[0m main prompt   \x1b[1mshift+←\x1b[0m next question   ", "  "]
SCROLLED = [*FULL[:4], "    1. Circle   ", "  \x1b[1;7m› 2. Square    \x1b[0m  ", *FULL[6:]]
CLIP_SPLIT = [" ", "  \x1b[38;5;75mWhich shape?", "\x1b[39m  \x1b[1;7m› 1. Circle      ", "\x1b[0m "]
CLIP_INLINE = ["", "  \x1b[38;5;75mWhich shape?\x1b[39m", "  \x1b[1;7m› 1. Circle      \x1b[0m", ""]
COLLAPSED = ["◦ Working (7s • esc to interrupt)", "• Queued follow-up inputs",
             "  \x1b[2m? \x1b[0;1m\x1b[38;5;75m2 questions\x1b[0m", "    \x1b[1mshift+←\x1b[0;2m to answer\x1b[0m", "› Ask Codex"]
UNASKED = {"questions": [{"id": q, "text": codex.question_line({"title": t, "options": o})} for q, t, o in (
    (Q_SHAPE, "Which shape?", ["Circle", "Square", "Other"]),
    (Q_COLOR, "Which color?", ["Red", "Blue"]), (Q_OTHER, "Which size?", ["Small", "Large"]))]}


class CodexQueueSkip(Sandbox):
    def setUp(self):
        super().setUp()
        config.session_path(SEAT).write_text(json.dumps({"cwd": str(self.root)}))
        self.receipt = codex.prepare(SEAT, self.root, None)

    def seat(self, name=SEAT, **fields):
        config.seat_state_path(name).write_text(json.dumps(fields))

    def observe(self, rows, seat=SEAT, receipt=None, run=True):
        with patch.dict(os.environ, {codex.RECEIPT_ENV: str(receipt or self.receipt)}):
            action = codex.skip_observer(seat, lambda: None if rows is None else "\n".join(rows) + "\n")()
        if run and action:
            action()
        return action

    def test_full_scrolled_clipped_and_sibling_after_lost_group(self):
        self.seat(unasked=UNASKED, queued_questions=[Q_SHAPE, Q_COLOR])
        with codex._locked_receipt(self.receipt) as data:
            data["skipped_questions"] = [codex.question_id("stale", 0)]
        self.assertIsNotNone(self.observe(SCROLLED))
        rec = config.session_records()[SEAT]
        self.assertEqual((codex.read(rec)["skipped_questions"], codex_skip.skipped(rec, UNASKED),
                          codex_skip.skipped(rec, {"questions": [UNASKED["questions"][1]]}),
                          watch.seat_read(SEAT)["unasked"]), ([Q_SHAPE], [Q_SHAPE], [], UNASKED))
        for key, val, rows in (("clipped_questions", [Q_SHAPE, Q_COLOR], CLIP_SPLIT),
                               ("queued_group", {"question_ids": [Q_SHAPE], "drawn": 1}, CLIP_INLINE)):
            self.seat(unasked=UNASKED, **{key: val})
            self.assertIsNotNone(self.observe(rows))
        self.seat(unasked=UNASKED)    # group lost: 4 rows allows only a same-[tool, call] sibling
        for bad in ([*FULL[:2], "  \x1b[38;5;75mWhich color?\x1b[39m   ", *FULL[3:]],
                    [" ", "  \x1b[38;5;75mWhich size?", "\x1b[39m  \x1b[1;7m› 1. Small ", "\x1b[0m "]):
            self.assertIsNone(self.observe(bad))
        self.assertIsNotNone(self.observe([" ", "  \x1b[38;5;75mWhich color?", "\x1b[39m  \x1b[1;7m› 1. Red ", "\x1b[0m "]))
        self.assertEqual(codex_skip.skipped(rec, UNASKED), [Q_SHAPE, Q_COLOR])

    def test_literal_options_negatives_rename_lost_claim_and_lock(self):
        q_opt = codex.question_id("call-3", 0)
        opts = {"questions": [{"id": q_opt, "text": codex.question_line({"title": "Use Options: fast", "options": ["Yes", "No"]})}]}
        self.seat(unasked=opts, queued_questions=[q_opt])
        for bad in (COLLAPSED, None, [*FULL[:2], "  \x1b[38;5;75mUse\x1b[39m   ", *FULL[3:]],
                    ["• Queued follow-up inputs", "  Use Options: fast", "  › 1. Yes", "  enter submit   ^] skip   shift+→ main prompt"]):
            self.assertIsNone(self.observe(bad))
        self.assertIsNotNone(self.observe([*FULL[:2], "  \x1b[38;5;75mUse Options: fast\x1b[39m   ", *FULL[3:]]))
        self.assertEqual(codex_skip.skipped(config.session_records()[SEAT], opts), [q_opt])
        for raw in (json.dumps({"unasked": {"questions": [{"id": Q_SHAPE, "text": "Which shape?"}, {"id": Q_COLOR, "text": "Which shape?"}]},
                                "queued_questions": [Q_SHAPE, Q_COLOR]}), "{corrupt"):
            config.seat_state_path(SEAT).write_text(raw)
            self.assertIsNone(self.observe(FULL))
        config.rename_session(SEAT, "beta")
        self.seat("beta", unasked=UNASKED, queued_questions=[Q_SHAPE])
        with self.receipt.open("r+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIsNotNone(self.observe(FULL))
        self.assertEqual(codex_skip.skipped(config.session_records()["beta"], UNASKED), [])
        self.assertIsNotNone(pending := self.observe(FULL, run=False))
        self.assertIsNotNone(self.observe(FULL))
        self.assertEqual(codex_skip.skipped(config.session_records()["beta"], UNASKED), [Q_SHAPE])
        codex.prepare("beta", self.root, None)    # lost claim: new launch receipt owns the seat
        self.assertIsNone(self.observe(FULL, receipt=self.receipt))
        self.receipt.unlink()
        pending()
        self.assertFalse(self.receipt.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
