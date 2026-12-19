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
    (Q_SHAPE, "Which shape?", ["Circle", "Square", "Other"]), (Q_COLOR, "Which color?", ["Red", "Blue"]), (Q_OTHER, "Which size?", ["Small", "Large"]))]}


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
        return (action(), action)[1] if run and action else action

    def test_origin(self):
        native = ["acme", "first"]
        latch = config.stop_path(SEAT)
        prompt = {"session": SEAT, "turn": 1, "native_turn": native}
        config.write_latch(latch, prompt)
        questions = [(q["text"], q["id"]) for q in UNASKED["questions"]]
        for clipped in (False, True):
            self.seat()
            self.assertTrue(watch.keep_questions(SEAT, questions, ask_origin=(native, clipped)))
            self.assertEqual(bool(self.observe(CLIP_SPLIT, run=False)), clipped)
        self.assertIsNone(self.observe(FULL))
        latch.unlink()
        os.mkfifo(latch)
        self.assertIsNone(self.observe(CLIP_SPLIT))
        config.write_latch(latch, prompt)
        config.rename_session(SEAT, "beta")
        config.stop_path("beta").write_text('{"turn":')
        self.assertIsNotNone(self.observe(CLIP_SPLIT))
        self.assertEqual(codex_skip.skipped(config.session_record("beta"), UNASKED), [Q_SHAPE])

    def test_full_scrolled_clipped_and_sibling_after_lost_group(self):
        self.seat(unasked=UNASKED, queued_questions=[Q_SHAPE, Q_COLOR])
        with codex._locked_receipt(self.receipt) as data:
            data["skipped_questions"] = [codex.question_id("stale", 0)]
        self.assertIsNotNone(self.observe(SCROLLED))
        rec = config.session_records()[SEAT]
        self.assertEqual((codex.read(rec)["skipped_questions"], codex_skip.skipped(rec, UNASKED),
                          codex_skip.skipped(rec, {"questions": [UNASKED["questions"][1]]}), watch.seat_read(SEAT)["unasked"]), ([Q_SHAPE], [Q_SHAPE], [], UNASKED))
        for key, val, rows in (("clipped_questions", [Q_SHAPE, Q_COLOR], CLIP_SPLIT),
                               ("queued_group", {"question_ids": [Q_SHAPE], "drawn": 1}, CLIP_INLINE)):
            self.seat(unasked=UNASKED, **{key: val})
            self.assertIsNotNone(self.observe(rows))
        self.seat(unasked=UNASKED)    # group lost, no origin: 4 rows allows only a same-[tool, call] sibling
        for bad in ([*FULL[:2], "  \x1b[38;5;75mWhich color?\x1b[39m   ", *FULL[3:]],
                    [" ", "  \x1b[38;5;75mWhich size?", "\x1b[39m  \x1b[1;7m› 1. Small ", "\x1b[0m "],
                    [FULL[2], FULL[4], FULL[8], " "]):    # unsupported 4-row expanded layout
            self.assertIsNone(self.observe(bad))
        self.assertIsNotNone(self.observe([" ", "  \x1b[38;5;75mWhich color?", "\x1b[39m  \x1b[1;7m› 1. Red ", "\x1b[0m "]))
        self.assertEqual(codex_skip.skipped(rec, UNASKED), [Q_SHAPE, Q_COLOR])
        for bad_id in (None, "", ["request_user_input_async", "call-old", 0], {"call": "old"}):
            mixed = {"questions": [{"text": "Which shape?", **({} if bad_id is None else {"id": bad_id})}, UNASKED["questions"][0]]}
            self.seat(unasked=mixed, clipped_questions=[Q_SHAPE])
            self.assertEqual((bool(self.observe(CLIP_SPLIT)), codex_skip.skipped(rec, mixed)), (True, [Q_SHAPE]))

    def test_literal_options_negatives_rename_lost_claim_and_lock(self):
        q_opt = codex.question_id("call-3", 0)
        for title, opts_list in (("Which shape?", ["Circle · Oval", "Square"]), ("Which shape?", ["Circle · 2. Oval", "Square"]),
                                 ("Use Options: fast", ["Yes", "No"])):
            opts = {"questions": [{"id": q_opt, "text": codex.question_line({"title": title, "options": opts_list})}]}
            self.seat(unasked=opts, queued_questions=[q_opt])
            self.assertEqual((bool(self.observe([*FULL[:2], f"  \x1b[38;5;75m{title}\x1b[39m   ", *FULL[3:]])),
                              codex_skip.skipped(config.session_records()[SEAT], opts)), (True, [q_opt]))
        for bad in (COLLAPSED, None, [*FULL[:2], "  \x1b[38;5;75mUse\x1b[39m   ", *FULL[3:]],
                    ["• Queued follow-up inputs", "  Use Options: fast", "  › 1. Yes", "  enter submit   ^] skip   shift+→ main prompt"]):
            self.assertIsNone(self.observe(bad))
        dup = {"questions": [{"id": Q_SHAPE, "text": "Which shape?"}, {"id": Q_COLOR, "text": "Which shape?"}]}
        for raw, rows in ((json.dumps({"unasked": dup, "queued_questions": [Q_SHAPE, Q_COLOR]}), FULL),
                          (json.dumps({"unasked": dup, "queued_questions": [Q_SHAPE]}), FULL),
                          (json.dumps({"unasked": dup, "clipped_questions": [Q_SHAPE]}), CLIP_SPLIT), ("{corrupt", FULL)):
            config.seat_state_path(SEAT).write_text(raw)
            self.assertIsNone(self.observe(rows))
        config.rename_session(SEAT, "beta")
        self.seat("beta", unasked=UNASKED, queued_questions=[Q_SHAPE])
        with self.receipt.open("r+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertIsNotNone(self.observe(FULL))
        self.assertEqual(codex_skip.skipped(config.session_records()["beta"], UNASKED), [])
        self.assertIsNotNone(pending := self.observe(FULL, run=False))
        self.assertEqual((bool(self.observe(FULL)), codex_skip.skipped(config.session_records()["beta"], UNASKED)), (True, [Q_SHAPE]))
        new_receipt = codex.prepare("beta", self.root, None)    # lost claim: old receipt still exists
        self.assertIsNone(self.observe(FULL, receipt=self.receipt))
        self.receipt.unlink()
        pending()
        self.assertFalse(self.receipt.exists())
        self.assertIsNotNone(live := self.observe(FULL, receipt=new_receipt, run=False))
        new_receipt.unlink()
        os.mkfifo(new_receipt)    # FIFO receipt must not block clipped read or action write
        self.seat("beta", unasked=UNASKED)
        self.assertIsNone(self.observe(CLIP_SPLIT, receipt=new_receipt))
        live()

    def test_distinct_options(self):
        ask = lambda call, a, b: ({"questions": [
            {"id": codex.question_id(call, i),
             "text": codex.question_line({"title": "Which size?", "options": o}) if isinstance(o, list) else o}
            for i, o in enumerate((a, b))]}, [codex.question_id(call, 0), codex.question_id(call, 1)])
        clip = lambda row: [" ", "  \x1b[38;5;75mWhich size?", f"\x1b[39m  \x1b[1;7m› {row}      ", "\x1b[0m "]
        (sizes, (q1, q2)), rec = ask("call-size", ["Small", "Large"], ["Mini", "Tall"]), config.session_records()[SEAT]
        self.seat(unasked=sizes)                                           # eligibility still holds
        self.assertIsNone(self.observe(clip("1. Small")))
        self.seat(unasked=sizes, clipped_questions=[q1, q2])
        full = [*FULL[:2], "  \x1b[38;5;75mWhich size?\x1b[39m   ", FULL[3], "  \x1b[1;7m› 1. Small    \x1b[0m  ", *FULL[5:]]
        for bad in (full, clip("2. Large"), clip("1. Small box"), clip("1. Small…"), clip("1. Small...")):
            self.assertIsNone(self.observe(bad))
        self.assertEqual((bool(self.observe(clip("1. Small"))), codex_skip.skipped(rec, sizes)), (True, [q1]))
        self.seat(unasked=sizes)                                           # second card also passes as same-call sibling
        self.assertEqual((bool(self.observe(clip("1. Mini"))), codex_skip.skipped(rec, sizes)), (True, [q1, q2]))
        for i, (a, b, row, pick) in enumerate((
                ("Small box", "Smaller box", "1. Small box", 0), ("Small · 2. Medium", "Mini", "1. Small · 2. Medium", 0),
                ("Small · 2. Medium", "Mini", "1. Smal", 0), ("Small ·  2. Medium", "Mini", "1. Small ·  2. Medium", 0),
                ("Small example · 2. Medium", "Mini", "1. Small example ·", 0),
                ("Small example · 2. Medium", "Mini", "1. Small example · 2", 0),
                ("Small example · 2. Medium", "Mini", "1. Small example · 2.", 0),
                ("Small example · 2. · 3. Medium", "Mini", "1. Small example · 2. · 3. Medium", 0),
                ("Small example · 2. · 3. Medium", "Mini", "1. Mini", 1))):
            pair, ids = ask(f"call-ok-{i}", [a, "Large"], [b, "Tall"])
            self.seat(unasked=pair, clipped_questions=ids)
            self.assertEqual((bool(self.observe(clip(row))), codex_skip.skipped(rec, pair)), (True, [ids[pick]]), (i, row))
        for i, (a, b, rows) in enumerate((
                (["Small box", "Large"], ["Smaller box", "Tall"], ("1. Small",)), (["Small", "Large"], ["Smaller", "Tall"], ("1. Small",)),
                (["Small box", "Large"], ["Small bag", "Tall"], ("1. Small box",)), (["Café", "Large"], ["Mini", "Tall"], ("1. Mini",)),
                (["Small café table", "Large"], ["Mini table", "Tall"], ("1. Mini table", "1. Small café table")),
                (["Small · Walnut", "Large"], ["Mini", "Tall"], ("1. Mini", "1. Small · Walnut")),
                (["Small ·", "Large"], ["Mini", "Tall"], ("1. Mini",)), (["Small", "Large"], "Which size?", ("1. Small",)))):
            pair, ids = ask(f"call-no-{i}", a, b)
            self.seat(unasked=pair, clipped_questions=ids)
            for row in rows:
                self.assertIsNone(self.observe(clip(row)), (i, row))


if __name__ == "__main__":
    unittest.main(verbosity=2)
