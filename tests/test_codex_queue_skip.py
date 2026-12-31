"""Codex launch receipts record explicit Ctrl+] skips of a single visible blue queued question."""
import fcntl, io, json, os, re, sys, unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, notify, questions, turn_end, watch
from agentkit.harness import codex, codex_skip

SEAT = "fix-api"
CARDS = Path(__file__).parent / "fixtures/codex-queue-cards.json"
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

    def test_a_card_beside_a_side_chat_may_be_that_chat_s(self):
        self.seat(unasked=UNASKED, queued_questions=[Q_SHAPE, Q_COLOR])
        self.assertIsNone(self.observe([" This only … ×                 +  ›", *FULL], run=False))
        self.assertIsNotNone(self.observe(FULL, run=False))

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

    def test_a_card_is_known_by_its_words(self):
        """Captured from Codex 0.180.0, each beside questions that nearly read the same.  One drawn in fewer
        words or other numbers than it was asked in is `unknown`."""
        self.enterContext(patch.dict(os.environ, {config.SESSION_ENV: SEAT}))
        line = lambda title, *options: codex.question_line({"title": title, "options": list(options)})
        calls = iter(range(999))

        def keep(*texts):
            ids = [codex.question_id(f"call-{next(calls)}", 0) for _ in texts]
            watch.keep_questions(SEAT, list(zip(texts, ids)))
            return ids

        def skip(pane):
            """Which were skipped once Ctrl+] was pressed on that card, and what is still asked."""
            watch.seat_write(SEAT, queued_questions=[q["id"] for q in watch.questions_kept(watch.seat_read(SEAT)["unasked"])])
            self.observe(pane)
            return codex.read(config.session_record(SEAT)).get("skipped_questions"), questions.pending(SEAT)

        for turn, card in enumerate(json.loads(CARDS.read_text(encoding="utf-8")), 1):
            asked, *near = (line(*question) for question in [card["asked"], *card["near"]])
            pane = [f"• {card['near'][0][0]}", "", *card["pane"].splitlines()]    # said in the chat too
            placed = lambda at, of: [re.sub(r"\d+ of \d+", f"{at} of {of}", row) for row in pane]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": turn, "blocks": 0})
            self.receipt = codex.prepare(SEAT, self.root, None)
            watch.seat_write(SEAT, unasked=None)
            with self.subTest(asked, turn=turn), redirect_stdout(io.StringIO()):
                first, last = keep(*near, asked)[-1], placed(len(near) + 1, len(near) + 1)
                if card.get("unknown"):     # nor is it taken for another
                    self.assertEqual(skip(last), (None, [*near, asked]))
                    continue
                self.assertEqual(skip(last), ([first], near))
                self.assertEqual(([first, *keep(asked)], near), skip(last))      # asked again, it is a card of its own
                if last == pane:
                    continue
                # those taken back stay drawn, ahead of the same one asked since
                watch.seat_write(SEAT, unasked=None)
                keep(near[0], asked), notify.settled()
                new = keep(asked, *near)[0]
                self.assertEqual(skip(placed(2, len(near) + 3))[1], [asked, *near])
                self.assertEqual((skip(placed(3, len(near) + 3))[1], new in codex.read(config.session_record(SEAT))["skipped_questions"]), (near, True))
        shape, color = line("Which shape?", "Circle", "Square"), line("Which color?", "Red", "Blue")
        alone = [FULL[0], *FULL[2:8], FULL[8].split("   \x1b[1mshift+←")[0]]
        for texts, pane, gone in (
                ([shape], FULL, 0),     # one taken back, drawn ahead of the same one asked since, has a title of one row too
                ([shape], [row.replace("1 of 2", "2 of 2") for row in FULL], 1),
                ([shape, color], alone, 1)):     # the other gone unrecorded
            self.receipt = codex.prepare(SEAT, self.root, None)
            watch.seat_write(SEAT, unasked=None)
            ids = keep(*texts)
            self.assertEqual(skip(pane), (ids[:gone] or None, texts[gone:]))
        watch.seat_write(SEAT, unasked={"questions": [{"text": shape, "id": "[" * 200_000}]})     # an id nothing can read
        self.assertEqual(skip(alone)[1], [])

    def test_one_taken_back_is_skipped_for_itself(self):
        """Codex draws its card on till the turn ends.  Only the place tells it from the same question asked since."""
        text, other = "Which shape? Options: 1. Circle · 2. Square", "Which shape? Options: 1. Round · 2. Flat"
        low, second = [FULL[0], *FULL[2:]], [row.replace("1 of 2", "2 of 2") for row in FULL]      # too low for its place
        option_2 = [row.replace("1. Circle", "2. Square") for row in CLIP_SPLIT]
        asked = lambda turn, *question: watch.keep_questions(SEAT, [question], (["acme", turn], False))
        gone = lambda: codex_skip.skipped(config.session_record(SEAT), watch.seat_read(SEAT).get("unasked"))     # of those still asked
        for step, (back, since, turn, pane, skipped) in enumerate((
                (text, text, "1", CLIP_SPLIT, None), (text, text, "1", low, None), (text, text, "1", FULL, None), (text, text, "1", second, [Q_COLOR]),
                (text, text, "2", CLIP_SPLIT, [Q_COLOR]), (text, other, "1", CLIP_SPLIT, None), (text, other, "1", low, None),      # "2": a turn later
                (other, text, "1", CLIP_SPLIT, [Q_COLOR]), (other, text, "1", low, [Q_COLOR]), ("Which shape?", text, "1", option_2, [Q_COLOR]))):
            self.receipt = codex.prepare(SEAT, self.root, None)
            with self.subTest(step), patch.dict(os.environ, {config.SESSION_ENV: SEAT}), redirect_stdout(io.StringIO()):
                self.seat(queued_questions=[Q_COLOR])
                asked("1", back, Q_SHAPE), notify.settled(), asked("1", "Which size?", Q_OTHER), notify.settled(), asked(turn, since, Q_COLOR)
                self.observe(pane)
                self.assertEqual(gone(), skipped or [])
        for back, of, skipped in (("Which size?", "1 of 2", [Q_COLOR]), (text, "1 of 2", [Q_COLOR]), (text, "2 of 2", None), ("Which size?", "1 of 3", None)):      # asked after it
            self.receipt = codex.prepare(SEAT, self.root, None)
            self.seat(**{key: {"questions": [{"text": q, "id": card, "at": at}]} for key, q, card, at in (("unasked", text, Q_COLOR, 1), ("taken_back", back, Q_OTHER, 2))})
            self.observe([row.replace("1 of 2", of) for row in FULL])
            self.assertEqual(gone(), skipped or [], (back, of))

        square, size, sizes = text.replace("Circle", "Round"), "Which size?", codex.question_line({"title": "Which size?", "options": ["S", "M", "L"]})
        literal = codex.question_line({"title": "Which shape?", "options": ["1. Circle", "2. Square · 3. Triangle"]})
        numbered = [row.replace("Circle", "1. Circle").replace("Square", "2. Square · 3. Triangle") for row in FULL]
        narrow = json.loads(CARDS.read_text(encoding="utf-8"))[9]["pane"].splitlines()
        narrow = narrow[next(n for n, row in enumerate(narrow) if "Which" in row):]      # neither its place nor whole keys
        alone = [*low[:-2], FULL[8].split("   \x1b[1mshift+←")[0]]
        third = codex.question_id("call-3", 0)
        # after `back` is taken back: each question asked since, and each card Ctrl+] is pressed on
        for name, back, steps, skipped in (
                ("a twin gone unrecorded, or not drawn yet", text, [(text, Q_SHAPE), (square, Q_COLOR), option_2, FULL], []),
                ("the last drawn", text, [(text, Q_SHAPE), (square, Q_COLOR), second], [Q_SHAPE]),
                ("its own skipped before", text, [(size, Q_COLOR), FULL, (text, third), CLIP_SPLIT], [third]),
                ("its own skipped twice, before the next look of the queue", text, [(size, Q_COLOR), FULL, (text, third), FULL], []),
                ("one asked since, at another's place", size, [(size, Q_COLOR), (text, third), FULL], []),
                ("its own skipped with none asked", text, [alone, (text, third), CLIP_SPLIT], [third]),
                ("numbers in a choice", literal, [(literal, Q_SHAPE), numbered], []),
                ("keys cut short", sizes, [(sizes, Q_SHAPE), narrow], [])):
            self.receipt = codex.prepare(SEAT, self.root, None)
            with self.subTest(name), patch.dict(os.environ, {config.SESSION_ENV: SEAT}), redirect_stdout(io.StringIO()):
                self.seat(clipped_questions=[Q_SHAPE, Q_COLOR, third])
                asked("1", back, Q_OTHER), notify.settled()
                for step in steps:
                    asked("1", *step) if isinstance(step, tuple) else self.observe(step)
                self.assertEqual(gone(), skipped)

    def test_one_asked_while_others_are_taken_back(self):
        """The hook of a question asked meanwhile holds the record alone: it is taken back too, or stands."""
        put = watch._seat_put

        def putting(name, data, fields):
            if "taken_back" in fields:
                with watch.seat_lock(SEAT, wait=False) as free:
                    self.assertFalse(free)
            return put(name, data, fields)

        clear = notify.clear
        with patch.dict(os.environ, {config.SESSION_ENV: SEAT}), redirect_stdout(io.StringIO()), patch.object(watch, "_seat_put", putting), \
                patch.object(notify, "clear", lambda *args, **kw: (watch.keep(SEAT, "Which shape?", Q_SHAPE), clear(*args, **kw))):
            watch.keep(SEAT, "Which size?", Q_OTHER)
            notify.settled()
        self.assertEqual((questions.pending(SEAT), [q["id"] for q in watch.questions_kept(watch.seat_read(SEAT)["taken_back"])]), (["Which shape?"], [Q_OTHER]))

    def test_stop_skip(self):
        shape, color, size = (q["text"] for q in UNASKED["questions"])
        row = lambda title, opt1, opt2: [*FULL[:2], f"  \x1b[38;5;75m{title}\x1b[39m   ", FULL[3],
                                         f"  \x1b[1;7m› 1. {opt1}    \x1b[0m  ", f"    2. {opt2}   ", *FULL[7:]]
        color_pane, size_pane = row("Which color?", "Red", "Blue"), row("Which size?", "Small", "Large")
        latch = lambda: config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": 1, "blocks": 0})
        rec = lambda: config.session_record(SEAT)
        def promote():
            with notify.session_lock(SEAT):
                return notify.ask_kept(SEAT)

        # Mixed group: actual skip drops only the dismissed card from reminder and promotion; records stay intact at reminder.
        latch()
        pair = {"questions": UNASKED["questions"][:2]}
        self.seat(unasked=pair, queued_questions=[Q_SHAPE, Q_COLOR])
        self.assertIsNotNone(self.observe(FULL))
        reason = turn_end.held(SEAT, {"last_assistant_message": "Done."}, [])
        self.assertIn(color, reason)
        self.assertNotIn(shape, reason)
        self.assertEqual((watch.seat_read(SEAT)["unasked"], codex.read(rec())["skipped_questions"], notify.last(SEAT)),
                         (pair, [Q_SHAPE], None))
        self.assertEqual(turn_end.judge(SEAT, json.dumps({"hook_event_name": "Stop", "last_assistant_message": color}), []), "")
        self.assertTrue(promote())
        self.assertEqual((notify.questions(notify.last(SEAT)), notify.notice_question_ids(notify.last(SEAT)),
                          watch.seat_read(SEAT).get("unasked")), ([color], [Q_COLOR], None))

        # Standing notice is preserved even when a kept card with the same words is skipped.
        self.seat(unasked={"questions": [UNASKED["questions"][1]]}, queued_questions=[Q_COLOR])
        self.assertIsNotNone(self.observe(color_pane))
        self.assertEqual(questions.pending(SEAT), [color])

        # Last skip with finished plan: Stop stands with no reminder and no promoted notice.
        notify.clear(SEAT)
        latch()
        self.assertEqual(turn_end.judge(SEAT, json.dumps({"hook_event_name": "Stop", "last_assistant_message": "Done."}), []), "")
        self.assertFalse(promote())
        self.assertEqual((notify.last(SEAT), watch.seat_read(SEAT).get("unasked")), (None, None))

        # Unfinished plan with only a dismissed card: blocks on open work, keeping records intact; existing stuck notice stays.
        config.plan_path(SEAT).write_text("- [ ] finish acme\n")
        only_color = {"questions": [UNASKED["questions"][1]]}
        self.seat(unasked=only_color)
        latch()
        self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), turn_end.REASON)
        self.assertEqual((watch.seat_read(SEAT)["unasked"], codex.read(rec())["skipped_questions"], notify.last(SEAT)),
                         (only_color, [Q_COLOR], None))
        notify.record(SEAT, "needs", f"{turn_end.STUCK} stalled")
        latch()
        self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), "")
        self.assertEqual(notify.questions(notify.last(SEAT)), [f"{turn_end.STUCK} stalled"])
        notify.clear(SEAT)

        # Mid-held races: skip, answer, resolved standing notice (no cached told()), or newly kept question between pending() reads.
        def after_first(action):
            real, seen = questions.pending, [0]
            def step(name, *_):
                out = real(name)
                seen[0] += 1
                if seen[0] == 1:
                    action()
                return out
            return patch.object(questions, "pending", side_effect=step)

        only_size = {"questions": [UNASKED["questions"][2]]}
        self.seat(unasked=only_size, queued_questions=[Q_OTHER])
        latch()
        with after_first(lambda: self.assertIsNotNone(self.observe(size_pane))):
            self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), turn_end.REASON)
        self.assertEqual(codex_skip.skipped(rec(), only_size), [Q_OTHER])

        self.seat(unasked={"questions": [{"id": Q_SHAPE, "text": shape, "at": 1}]})
        latch()
        with after_first(lambda: self.assertTrue(notify.answered(SEAT, 2, replies=[Q_SHAPE]))):
            self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), turn_end.REASON)

        self.seat()
        notify.record(SEAT, "needs", color)
        self.assertTrue(turn_end.told(SEAT, 1))
        latch()
        with after_first(lambda: notify.clear(SEAT)):
            self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), turn_end.REASON)

        fresh = codex.question_id("call-fresh", 0)
        for msg, expected in ((color, ""), ("Done.", color)):
            self.seat()
            latch()
            with after_first(lambda: watch.keep(SEAT, color, question_id=fresh)):
                out = turn_end.held(SEAT, {"last_assistant_message": msg}, [])
            self.assertIn(expected, out) if expected else self.assertEqual(out, "")

        # Existing stuck notice with mid-held skip stays intact; a new question after a dismissed card still reminds.
        notify.record(SEAT, "needs", f"{turn_end.STUCK} stalled")
        stuck = notify.last(SEAT)
        only_shape = {"questions": UNASKED["questions"][:1]}
        self.seat(unasked=only_shape, queued_questions=[Q_SHAPE])
        self.assertEqual(codex_skip.skipped(rec(), only_shape), [])
        latch()
        with after_first(lambda: self.assertIsNotNone(self.observe(FULL))):
            self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), "")
        self.assertEqual((notify.last(SEAT), codex_skip.skipped(rec(), only_shape)), (stuck, [Q_SHAPE]))
        latch()
        with after_first(lambda: watch.keep(SEAT, color, question_id=fresh)):
            self.assertIn(color, turn_end.held(SEAT, {"last_assistant_message": "Done."}, []))
        self.assertIsNone(notify.last(SEAT))

        # Dismissing the last real question while reading the closing message still honors an existing stuck notice.
        notify.record(SEAT, "needs", f"{turn_end.STUCK} stalled")
        stuck = notify.last(SEAT)
        self.seat(unasked=only_color, queued_questions=[Q_COLOR])
        transcript = self.root / "transcript.jsonl"
        entry = lambda msg: json.dumps({"type": "assistant", "message": {"content": [{"text": msg}]}}) + "\n"
        transcript.write_text(entry("Done."))
        latch()
        orig_msg, ran = turn_end.last_message, []
        def dismiss_on_msg(payload):
            out = orig_msg(payload)
            if not ran:
                ran.append(True)
                self.assertIsNotNone(self.observe(color_pane))
            return out
        with patch.object(turn_end, "last_message", side_effect=dismiss_on_msg):
            self.assertEqual(turn_end.held(SEAT, {"transcript_path": str(transcript)}, []), "")
        self.assertEqual(notify.last(SEAT), stuck)

        # A kept stuck notice promoted between notify.last() and seat_read() is still seen and honored.
        notify.clear(SEAT)
        self.seat()
        turn_end.asked_owner(SEAT, "paused")
        watch.turn_ended(SEAT)
        orig_last, promoted = notify.last, []
        def promote_on_first(name, **kw):
            notice = orig_last(name, **kw)
            if not promoted:
                promoted.append(True)
                self.assertTrue(promote())
            return notice
        latch()
        with patch.object(notify, "last", side_effect=promote_on_first):
            self.assertEqual(turn_end.held(SEAT, {"last_assistant_message": "Done."}, []), "")
        self.assertEqual(notify.questions(notify.last(SEAT)), [f"{turn_end.STUCK} paused"])

        # Skipping during stuck-notice cleanup is reflected in the final reminder and unfinished-work gate.
        notify.record(SEAT, "needs", f"{turn_end.STUCK} stalled")
        self.seat(unasked=pair, queued_questions=[Q_SHAPE, Q_COLOR])
        orig_clear = notify.clear
        def skip_during_clear(name, **kw):
            if kw.get("prefix") == turn_end.STUCK:
                self.assertIsNotNone(self.observe(FULL))
            return orig_clear(name, **kw)
        latch()
        with patch.object(notify, "clear", side_effect=skip_during_clear):
            out = turn_end.held(SEAT, {"last_assistant_message": "Done."}, [])
        self.assertEqual((shape in out, color in out), (False, False))   # Q_COLOR already skipped on receipt, Q_SHAPE skipped in clear
        self.assertEqual(out, turn_end.REASON)

        # Mutations while reading the transcript and late closing transcript entries are both observed.
        config.plan_path(SEAT).unlink()
        for case, setup, mutate in (
                ("keep", lambda: None, lambda: watch.keep(SEAT, color, question_id=fresh)),
                ("answer", lambda: self.seat(unasked={"questions": [{"id": fresh, "text": color, "at": 1}]}),
                 lambda: self.assertTrue(notify.answered(SEAT, 2, replies=[fresh]))),
                ("resolve", lambda: notify.record(SEAT, "needs", color), lambda: notify.clear(SEAT))):
            self.seat()
            notify.clear(SEAT)
            setup()
            latch()
            orig, ran = turn_end.last_message, []
            def read_msg(payload, _orig=orig, _ran=ran, _mutate=mutate):
                out = _orig(payload)
                if not _ran:
                    _ran.append(True)
                    _mutate()
                return out
            with patch.object(turn_end, "last_message", side_effect=read_msg):
                res = turn_end.held(SEAT, {"transcript_path": str(transcript)}, [])
            self.assertEqual(color in res, case == "keep", case)

        self.seat()
        notify.clear(SEAT)
        config.plan_path(SEAT).write_text("- [ ] finish acme\n")
        transcript.write_text("")
        latch()
        real_pending, reads = questions.pending, [0]
        def append_on_second(name):
            out = real_pending(name)
            reads[0] += 1
            if reads[0] == 2:
                transcript.write_text(entry("Done."))
            return out
        with patch.object(questions, "pending", side_effect=append_on_second):
            self.assertEqual(turn_end.held(SEAT, {"transcript_path": str(transcript)}, []), turn_end.REASON)

        # Fresh question with a different id and identical words is not hidden by the dismissed card.
        config.plan_path(SEAT).write_text("- [ ] finish acme\n")
        self.seat(unasked=only_color, queued_questions=[Q_COLOR])
        self.assertIsNotNone(self.observe(color_pane))
        watch.keep(SEAT, color, question_id=fresh)
        self.assertEqual(codex_skip.skipped(rec(), watch.seat_read(SEAT)["unasked"]), [Q_COLOR])
        latch()
        self.assertIn(color, turn_end.held(SEAT, {"last_assistant_message": "Done."}, []))
        self.assertEqual(turn_end.judge(SEAT, json.dumps({"hook_event_name": "Stop", "last_assistant_message": color}), []), "")
        self.assertTrue(promote())
        self.assertEqual((notify.questions(notify.last(SEAT)), notify.notice_question_ids(notify.last(SEAT))), ([color], [fresh]))

    def test_cards_that_read_alike(self):
        """Their place tells them apart, of one call or of several and whatever else is kept, with no look needed."""
        line = lambda title, *options: codex.question_line({"title": title, "options": list(options)})
        color, size, other = line("Which color?", "Red", "Blue"), line("Which size?", "Small", "Large"), line("Which color?", "Green", "Pink")

        def card(at=1, of=1, title="Which color?", opts=("Red", "Blue"), own="Other"):
            foot = FULL[8] if at < of else FULL[8].split("   \x1b[1mshift+←")[0].replace("main prompt", "main prompt" if at == 1 else "prev question")
            return [FULL[0], *([f"  \x1b[2m{at} of {of}\x1b[0m   "] if of > 1 else ()), f"  \x1b[38;5;75m{title}\x1b[39m   ", FULL[3],
                    f"  \x1b[1;7m› 1. {opts[0]}    \x1b[0m  ", f"    2. {opts[1]}   ", f"    3. {own}   ", FULL[7], foot, FULL[9]]

        def skip(texts, done, pane, ids=None, **state):
            """Which of `texts`, those `done` skipped before, is on the receipt once Ctrl+] was pressed on that card."""
            ids = ids or [codex.question_id("call", n) for n in range(len(texts))]
            self.receipt = codex.prepare(SEAT, self.root, None)
            with codex._locked_receipt(self.receipt) as receipt:
                receipt["skipped_questions"] = [ids[n] for n in done]
            self.seat(unasked=(kept := {"questions": [{"id": q, "text": text} for q, text in zip(ids, texts)]}),
                      **{key: [ids[n] for n in named] for key, named in state.items()})
            self.observe(pane)
            new = [ids.index(q) for q in codex_skip.skipped(config.session_record(SEAT), kept)][len(done):]
            return new[0] if new else None

        for texts, done, pane, picked in (
                ([color, color], [], card(1, 2), 0), ([color, color], [], card(2, 2), 1),
                ([color, color], [0], card(own="Orange"), 1), ([color, color], [1], card(), 0),
                ([size, color, color], [0], card(1, 2), 1), ([size, color, color], [0, 1], card(), 2),
                ([color, size, color], [], card(3, 3), 2), ([color, size, color], [0], card(2, 2), 2),
                # drawn before the last skip
                ([color, color], [0], card(1, 2), None), ([color, color], [1], card(2, 2), None),
                ([color, size, color], [2], card(3, 3), None), ([color, other], [0], card(), None),
                ([color, color], [], card(), None), ([color, color, size], [], card(1, 2), None),     # one gone unrecorded
                # one taken back is drawn ahead
                ([color, color], [], card(3, 3), 1), ([color, color], [], card(1, 3), None), ([color, color], [0], card(3, 3), 1),
                # not what was asked
                ([color, color], [], card(1, 2, opts=("Green", "Pink")), None),
                ([line("Which color?", "Red", "Blue", "Orange")] * 2, [], card(1, 2, own="Orange"), None),
                # words that look like a list
                ([line("Which color?", "Red", "Other")] * 2, [], card(1, 2, opts=("Red", "Other"), own="Other (write an answer)"), 0),
                ([line("Pick Options: 1. A", "Red · 2. Blue", "Café")] * 2, [], card(1, 2, "Pick Options: 1. A", ("Red · 2. Blue", "Café")), 0)):
            for ids in (None, [codex.question_id(f"call-{n}", 0) for n in range(len(texts))]):
                with self.subTest(texts, done=done, pane=pane, ids=ids):
                    self.assertEqual(skip(texts, done, pane, ids, queued_questions=[n for n in range(len(texts)) if n not in done]), picked)
                    self.assertEqual(skip(texts, done, pane, ids), picked)
        # four rows show no place: the one left, once a look names the skipped one no more
        clip = [" ", "  \x1b[38;5;75mWhich color?", "\x1b[39m  \x1b[1;7m› 1. Red      ", "\x1b[0m "]
        for named, picked in (([0, 1], None), ([1], 1)):
            self.assertEqual(skip([color, color], [0], clip, clipped_questions=named), picked)
        # all skipped, the turn's end asks nothing
        self.assertEqual(skip([color, color], [0], card()), 1)
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": 1, "blocks": 0})
        self.assertEqual(turn_end.judge(SEAT, json.dumps({"hook_event_name": "Stop", "last_assistant_message": "Done."}), []), "")
        with notify.session_lock(SEAT):
            self.assertFalse(notify.ask_kept(SEAT))
        self.assertEqual((notify.last(SEAT), watch.seat_read(SEAT).get("unasked")), (None, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
