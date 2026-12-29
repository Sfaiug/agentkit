"""Paging through Codex's expanded queued questions keeps the seat on `needs you`.

Codex 0.178.0 captures (blank rows omitted, names invented) across 105 down to 24 columns,
styled and plain, run through `test_codex_live_questions`'s sandbox and card pass.
"""

import json
import os
import unittest
from unittest.mock import patch

from test_codex_live_questions import BARE, COMPOSER, CodexLiveQuestions, PANES, SEAT, WORKING
from test_codex_question_cards import ALLOWED, ASKS, CALL
from agentkit import config, looker, notify, orch, watch
from agentkit.harness import codex

BODY = ["• Queued follow-up inputs", "  2 of 3", "  Which shape?", "  › 1. Circle",
        "    2. Square", "    3. Other"]
PREV_NEXT = "  enter submit   ^] skip   shift+→ prev question   shift+← next question"
PREV_ONLY = "  enter submit   ^] skip   shift+→ prev question"
NARROW_24 = ["  enter submit", "  ^] skip", "  shift+→ prev…", "  shift+← next…"]
WRAPPED_24 = [
    "\x1b[2m• \x1b[0mQueued follow-up", "\x1b[2m  \x1b[0minputs", "  \x1b[2m2 of 2",
    "\x1b[0m  \x1b[38;5;75mWhich shape?", "  \x1b[1;7m› 1. Circle", "\x1b[0m    2. Square",
    "    3. Other", "  \x1b[1menter\x1b[0m submit", "  \x1b[1m^]\x1b[0m skip",
    "  \x1b[1mshift+→\x1b[0m prev…",
]
# Codex 0.180.0 at 40x9: no keys or count, only the start of the title and room for an answer.
TITLE_ROWS = ["Should the old pages stay up after", "the move?", "", "The new site has every page of the",
              "old one except the 14 press releases", "from before 2020. Eleven of them"]
TITLE = " ".join(filter(None, TITLE_ROWS)) + " have no replacement."
TOP = ["", *(f"  \x1b[38;5;75m{row}\x1b[39m" for row in TITLE_ROWS)]
TALL = [*TOP, "  \x1b[2mType your answer\x1b[0m", ""]
PAGES = (
    ("queued", PANES["queued"], "? 2 questions"),
    ("first", PANES["open"], "enter submit ^] skip shift+→ main prompt shift+← next question"),
    ("second-105", [WORKING, *BODY, PREV_NEXT],
     "enter submit ^] skip shift+→ prev question shift+← next question"),
    ("last-105", [WORKING, *BODY, PREV_ONLY], "enter submit ^] skip shift+→ prev question"),
    ("second-56", [WORKING, *BODY, PREV_ONLY, "  shift+← next question"],
     "enter submit ^] skip shift+→ prev question"),
    ("second-30", [WORKING, *BODY, "  enter submit   ^] skip", "  shift+→ prev question",
                   "  shift+← next question"], "enter submit ^] skip"),
    ("last-30", [WORKING, *BODY, "  enter submit   ^] skip", "  shift+→ prev question"],
     "enter submit ^] skip"),
    ("second-24", [WORKING, *BODY, *NARROW_24], "enter submit"),
    ("last-24", [WORKING, *BODY, *NARROW_24[:3]], "enter submit"),
    ("first-24", [WORKING, *BODY, "  enter submit", "  ^] skip", "  shift+→ main prompt",
                  "  shift+← next…"], "enter submit"),
    ("styled-105", [WORKING, *BODY, "\x1b[0m  \x1b[1menter\x1b[0m submit   \x1b[1m^]\x1b[0m skip"
                    "   \x1b[1mshift+→\x1b[0m prev question   \x1b[1mshift+←\x1b[0m next question"],
     "enter submit ^] skip shift+→ prev question shift+← next question"),
    ("styled-24", [WORKING, *BODY, "  \x1b[1menter\x1b[0m submit", "  \x1b[1m^]\x1b[0m skip",
                   "  \x1b[1mshift+→\x1b[0m prev…", "  \x1b[1mshift+←\x1b[0m next…"],
     "enter submit"),
)
NOT_ASKING = {
    "old transcript": [*BODY[1:], PREV_NEXT, "• Ran sleep 5", WORKING, *BARE],
    "old narrow transcript": [*BODY[1:], *NARROW_24, "• Ran sleep 5", WORKING, *BARE],
    "drafted hint": [WORKING, "› What is", PREV_NEXT, *BARE[1:]],
    "drafted narrow hint": [WORKING, "› What is", *NARROW_24, *BARE[1:]],
    "streamed quote": ["› Show the controls", PREV_NEXT, COMPOSER[0], "› Tidy", COMPOSER[2],
                       "  tab to queue message · esc to interrupt"],
    "counter only": [WORKING, *BODY],
    "arrows only": [WORKING, *BODY, "  shift+→ prev question   shift+← next question"],
    "prev without ellipsis": [WORKING, *BODY, "  enter submit   ^] skip   shift+→ prev"],
    "next without ellipsis": [WORKING, *BODY, PREV_ONLY + "   shift+← next"],
}


class CodexQueueNavigation(CodexLiveQuestions):
    def test_paging_stays_needs_you_with_one_card_until_cleared(self):
        for name, pane, reason in PAGES:
            self.assertEqual(self.looked(name, pane), ("needs you", reason), name)
        self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])

    def test_plain_quotes_and_partial_controls_do_not_ask(self):
        for name, pane in NOT_ASKING.items():
            self.assertEqual(self.looked(name, pane)[0], "working", name)
        self.assertEqual(self.posts, [])

    def test_wrapped_queue_title(self):
        for index, title in enumerate(("Which size?", "Which shape?")):
            watch.keep(SEAT, title, question_id=codex.question_id("call_1", index))

        def deliver(payload, _files, _message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
            return 0

        with patch.object(notify, "post", side_effect=deliver), \
                patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(notify.time, "time", side_effect=lambda: self.now):
            for _ in range(2):
                self.assertEqual(self.looked("queued"), ("needs you", "? 2 questions"))
            self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])
            self.assertEqual(self.looked("worked-on")[0], "working")
            for _ in range(2):
                self.assertEqual(self.looked("wrapped-24", WRAPPED_24), ("needs you", "enter submit"))
            self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])
        self.assertEqual(notify._visible_queued(
            "\n".join(["• Queued", "  follow-up", "  inputs", *WRAPPED_24[2:]]), "enter submit"), 2)
        for bad in ([*WRAPPED_24[:2], "  \x1b[38;5;75m2 of 2", *WRAPPED_24[3:]],
                    ["• Other heading", *WRAPPED_24[1:]],
                    [*WRAPPED_24[:2], WRAPPED_24[3], WRAPPED_24[2], *WRAPPED_24[4:]]):
            self.assertIsNone(notify._visible_queued("\n".join(bad), "enter submit"))

    def test_confirmed_group(self):
        ids = [codex.question_id("call_1", n) for n in range(2)]
        for n, qid in enumerate(ids):
            watch.keep(SEAT, f"Which shape {n}?", question_id=qid)
        saved = lambda name: (self.looked(name), watch.seat_read(SEAT)["queued_questions"])[1]
        self.assertEqual(saved("queued"), [])       # the look's own pane is no launch pane's
        with patch.object(orch, "launch_pane", return_value="%7"):
            self.assertEqual(saved("queued"), ids)
            self.assertEqual(saved("counting"), [])     # one drawn of two kept
            self.assertEqual(saved("worked-on"), [])

    def test_ask_origin(self):
        event = dict(CALL, session_id="acme", turn_id="first")
        ids = [codex.question_id(CALL["tool_use_id"], n) for n in range(2)]

        def prompt(turn):
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now,
                                                        "native_turn": ["acme", turn]})

        def ask(**change):
            self.assertEqual(codex.ask(dict(event, **change)), ALLOWED)
            return watch.AskOrigins(SEAT).active()

        prompt("first")
        first = watch.AskOrigins(SEAT)
        short = (4, "\n".join(COMPOSER[:4]))
        with patch.dict(os.environ, {orch.SOCKET_ENV: ""}), \
                patch.object(orch, "launch_pane", return_value="%7") as launch, \
                patch.object(watch, "_pane_frame", return_value=short) as frame:
            self.assertEqual(ask(), ids)
            launch.assert_called_once_with(SEAT, "")
            frame.assert_called_once_with("%7", "")
            first.retire(ids[:1])
            self.assertEqual(first.active(), ids[1:])
            notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=ids[:1])
            self.assertEqual([q["id"] for q in watch.seat_read(SEAT)["unasked"]["questions"]], ids[1:])
            self.assertEqual(ask(), ids[1:])

            for call, sample in (("tall", (9, WORKING)), ("unknown", None)):
                frame.return_value = sample
                self.assertEqual(ask(tool_use_id=call), ids[1:])
                watch.seat_write(SEAT, unasked=None)
                frame.return_value = short
                self.assertEqual(ask(tool_use_id=call), ids[1:])

            frame.reset_mock()
            self.assertEqual(ask(turn_id="other"), ids[1:])
            self.assertEqual(ask(tool_use_id=" "), ids[1:])
            frame.assert_not_called()
            watch.seat_write(SEAT, unasked=None)
            frame.side_effect = lambda *_: prompt("next") or short
            self.assertEqual(ask(tool_use_id="raced"), [])
            frame.side_effect = None
            event["turn_id"] = "next"
            self.assertEqual(ask(), ids)
            first.retire(ids)
            self.assertEqual(ask(tool_use_id="raced"), ids)

    def test_first_clipped(self):
        # Codex 0.179.0 at 105x4 from launch: three questions in one call behind an unchanged composer.
        clipped, seat, receipt = COMPOSER[:4], {"name": SEAT, "attached": False}, codex.prepare(SEAT, self.root, None)
        asks = [*ASKS, {"title": "Which size should acme use?", "options": ["Small", "Large"]}]
        ids, drawn = [codex.question_id(CALL["tool_use_id"], n) for n in range(3)], "\n".join(clipped) + "\n"
        self.status, short = "delivered", (4, "\n".join(clipped))
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": ["acme", "first"]})
        ask = lambda call: codex.ask(dict(CALL, session_id="acme", turn_id="first", tool_use_id=call,
                                          tool_input={"questions": asks}))
        reply = lambda *qs: notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=list(qs))
        look = lambda rows=clipped: self.looked("clipped", rows)[0]

        def seen():
            with patch.object(watch, "pane_text", return_value=drawn):
                watch.announce_state(seat, cfg=self.cfg, look=True, looked=True, auth_out={}, gh_out={}, token_out={})
            return watch.unseen(SEAT, "codex", drawn)

        def state():
            card = watch.session_state(SEAT, now=self.now, session=seat, cfg=self.cfg,
                                       auth_out={}, gh_out={}, token_out={}, card=True)
            return card["word"], card.get("question_ids")

        with patch.dict(os.environ, {orch.SOCKET_ENV: ""}), patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(watch, "_pane_frame", return_value=short) as frame, \
                patch.object(watch, "hook_facts", side_effect=lambda _n: self.fact):
            self.assertEqual((look(), seen()), ("working", False))
            self.assertEqual(ask(CALL["tool_use_id"]), ALLOWED)
            self.assertEqual((watch.unseen(SEAT, "codex", drawn), look(), look(), self.posts, self.card_event()["question_ids"]),
                             (True, "needs you", "needs you", ["🙋 Needs you · " + SEAT], ids))
            self.assertFalse(seen())
            reply(ids[0])
            self.assertEqual((state(), watch.unseen(SEAT, "codex", drawn), seen()), (("needs you", ids[1:]), True, False))
            reply(ids[1])
            rows = ["", "  \x1b[38;5;75m" + asks[2]["title"] + "\x1b[39m", "  \x1b[1;7m› 1. Small\x1b[0m", ""]
            decide, skip = watch.session_state, codex.skip_observer(SEAT, lambda: "\n".join(rows) + "\n", receipt)

            def skipping(*args, **kw):      # the last question skipped as Needs you is published
                answer = decide(*args, **kw)
                (save := skip()) and save()
                return answer

            self.assertEqual(state(), ("needs you", ids[2:]))
            with patch.object(watch, "session_state", side_effect=skipping):
                self.assertTrue(seen())
            self.assertEqual((state(), seen(), look(), len(self.posts)), (("working", None), False, "working", 1))
            # A second call's questions cleared at full height before any look retire there; a resize revives none.
            later = [codex.question_id("call-later", n) for n in range(3)]
            self.assertEqual((seen(), ask("call-later")), (False, ALLOWED))
            frame.return_value = (9, "\n".join(COMPOSER))
            self.assertEqual((watch.unseen(SEAT, "codex", drawn), watch._first_asks(SEAT, watch.seat_read(SEAT))),
                             (True, [["acme", "first"], later]))
            self.assertEqual((look(COMPOSER), watch.AskOrigins(SEAT).active()), ("working", []))
            frame.return_value = short
            self.assertEqual((look(), seen(), state()), ("working", False, ("working", None)))

    def test_origin_release(self):
        seat = {"name": SEAT, "pane": "%3", "legacy": True}
        ids = [codex.question_id("call_1", n) for n in range(3)]
        other, queued = WORKING, "\n".join(PANES["recounting"])
        short, whole = (8, queued), (9, WORKING)

        def ask(turn, questions):
            native = ["acme", turn]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": native})
            watch.keep_questions(SEAT, [(f"Which item {n}?", qid) for n, qid in enumerate(questions)], (native, True))

        def look(pane=other):
            watch.live_state(seat, "codex", pane, now=self.now)
            return watch.AskOrigins(SEAT).active()

        with patch.object(watch, "hook_facts", return_value=self.fact), \
                patch.object(orch, "launch_pane", return_value="%7") as launch, \
                patch.object(watch, "_pane_frame", return_value=short) as frame:
            ask("first", ids[:2])
            self.assertEqual(look(), ids[:2])
            launch.assert_called_once_with(SEAT, "")
            frame.assert_called_once_with("%7", "")
            partial = "\n".join(PANES["counting"])
            with patch.object(watch, "pane_text", return_value=partial):
                self.assertEqual(look(partial), ids[:2])
            watch.seat_write(SEAT, clipped_questions=ids[:2])
            frame.reset_mock()
            frame.return_value = whole
            watch.unseen(SEAT, "codex", other)
            frame.assert_called_once()
            self.assertEqual(watch.AskOrigins(SEAT).active(), ids[:2])
            frame.reset_mock()
            frame.side_effect = lambda *_: ask("first", ids[2:]) or whole
            self.assertEqual(look(), ids[2:])
            frame.assert_called_once_with("%7", "")
            frame.side_effect = None
            frame.return_value = short
            self.assertEqual(look(), ids[2:])

            def replace_turn(turn, result):
                watch.seat_write(SEAT, unasked=None)
                ask(turn, ids[1:])
                return result

            # Only the old turn's first id was a candidate when the capture started.
            watch.seat_write(SEAT, unasked=None, queued_questions=ids[:2])
            ask("first", ids[:1])
            frame.side_effect = lambda *_: replace_turn("next", (9, partial))
            self.assertEqual(look(), ids[1:])
            self.assertEqual(watch.seat_read(SEAT)["clipped_questions"], ids[:1])
            frame.side_effect = None
            with patch.object(watch, "pane_text", side_effect=lambda _: replace_turn("last", queued)):
                self.assertEqual(look(queued), ids[1:])

            pending = notify._pending_question_ids

            def reuse(name):
                before = pending(name)
                return replace_turn("reused", before) if watch._prompt_turn(name)[1] == ["acme", "last"] else before

            with patch.object(watch, "pane_text", return_value=queued), \
                    patch.object(notify, "_pending_question_ids", side_effect=reuse):
                self.assertEqual(look(queued), ids[1:])
                self.assertEqual(watch.seat_read(SEAT)["queued_questions"], ids[1:])

            def read(name):
                if len(pending(name)) == 1:
                    ask("final", ids[2:])
                return pending(name)

            watch.seat_write(SEAT, unasked=None)
            ask("final", ids[1:2])
            frame.reset_mock()
            with patch.object(watch, "pane_text", return_value=queued), \
                    patch.object(notify, "_pending_question_ids", side_effect=read):
                self.assertEqual(look(queued), [])
            frame.assert_not_called()
            self.assertEqual(watch.seat_read(SEAT)["queued_questions"], ids[1:])

    def test_answerable_when_clipped(self):
        clipped, ids, frame = COMPOSER[:4], [codex.question_id("call_1", n) for n in range(5)], [None]
        self.status, seat = "delivered", {"name": SEAT, "attached": False}
        prompt = lambda turn: config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": turn, "blocks": 0})
        set_frame = lambda h, rows, after=None: frame.__setitem__(
            0, (0, f"<height {h}>\n" + "\n".join(rows) + f"\n<height {after or h}>"))
        look = lambda name, pane=None, **kw: self.looked(name, pane, **kw)[0]
        reply = lambda qid: notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[qid])

        def tmux(*args, **_kw):
            if args[:2] == ("display-message", "-p") and "#{pane_height}" in args[4]:
                self.assertEqual((args[3], args[6:11]), ("%7", ("capture-pane", "-p", "-e", "-J", "-t")))
                return frame[0] or (0, "")
            return 0, ""

        def state(card=False):
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "pane_text", side_effect=AssertionError("no capture")):
                return watch.session_state(SEAT, now=self.now, session=seat, cfg=self.cfg,
                                           auth_out={}, gh_out={}, token_out={}, card=card)

        prompt(10000)
        with patch.object(watch.time, "time", return_value=9900):  # clock rollback at keep time
            watch.keep(SEAT, "Edit README.md?", question_id=ids[0]), watch.keep(SEAT, "Edit readme.md?", question_id=ids[1])
        with patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(watch, "hook_facts", side_effect=lambda _n: self.fact), \
                patch.object(notify.time, "time", side_effect=lambda: self.now):
            # Unreadable dimensions never start a hold; confirmed group alerts once while clipped -> full height.
            self.assertEqual((look("queued"), look("clipped", clipped), look("queued"), self.posts),
                             ("needs you", "working", "needs you", []))
            set_frame(4, clipped)
            self.assertEqual((look("clipped", clipped, attached=True), look("clipped", clipped), self.posts),
                             ("needs you", "needs you", []))
            self.assertEqual((look("clipped", clipped), watch.seat_read(SEAT)["state"], self.posts,
                              self.card_event()["question_ids"], self.card_event()["question_rule"]),
                             ("needs you", "at_prompt", ["🙋 Needs you · " + SEAT], ids[:2], notify.QUEUED_RULE))
            # Unchanged clipped pane stays seen; unreadable refresh, PostToolUse & restored second frame retain.
            with patch.object(watch, "pane_text", return_value="\n".join(clipped) + "\n"):
                watch.announce_state(seat, cfg=self.cfg, look=True, looked=True, auth_out={}, gh_out={}, token_out={})
            self.assertFalse(watch.unseen(SEAT, "codex", "\n".join(clipped) + "\n"))
            set_frame(4, clipped, after=34)
            self.assertEqual(look("clipped", clipped), "needs you")
            self.fact["event"] = "PostToolUse"
            set_frame(34, PANES["queued"])
            self.assertEqual((state()["word"], look("clipped", clipped), watch.seat_read(SEAT)["state"],
                              look("queued"), len(self.posts)),
                             ("needs you", "needs you", "at_prompt", "needs you", 1))
            # Rollout replies narrow by native id (never case-folded text) and release before answer_written.
            set_frame(4, clipped)
            self.assertEqual(look("clipped", clipped), "needs you")
            with patch.object(notify, "owner_messages", return_value=[{"at": self.now, "replies": [ids[1]]}]):
                self.assertEqual((state(card=True)["word"], state(card=True)["question_ids"]), ("needs you", [ids[0]]))
            with patch.object(notify, "owner_messages", return_value=[
                {"at": self.now, "replies": [ids[0]]}, {"at": self.now + 1, "replies": [ids[1]]}]):
                self.assertEqual(state(card=True)["word"], "working")
            # Partial and final answers while clipped release before any fresh look.
            reply(ids[0])
            self.assertEqual((state(card=True)["word"], state(card=True)["question_ids"]), ("needs you", [ids[1]]))
            reply(ids[1])
            self.assertEqual((state()["word"], look("clipped", clipped)), ("working", "working"))
            # First card while clipped names remaining ids and is recognized for queue replacement.
            self.fact["event"] = "UserPromptSubmit"
            watch.keep(SEAT, "Which port?", question_id=ids[2]), watch.keep(SEAT, "Which host?", question_id=ids[3])
            self.assertEqual(look("queued"), "needs you")
            reply(ids[2])
            self.assertEqual((look("clipped", clipped), len(self.posts), self.card_event()["question_ids"]),
                             ("needs you", 2, [ids[3]]))
            reply(ids[3]), watch.keep(SEAT, "Which branch?", question_id=ids[4])
            self.assertEqual((look("counting"), look("counting"), len(self.posts), self.card_event()["question_ids"]),
                             ("needs you", "needs you", 3, [ids[4]]))
            # Stop, Interrupt, normal height (>= 9), later prompt and old records without turn owner release.
            self.assertEqual(look("clipped", clipped), "needs you")
            for end in ("Interrupt", "Stop"):
                self.fact["event"] = end
                self.assertNotEqual(state()["word"], "needs you", end)
            self.fact["event"] = "UserPromptSubmit"
            set_frame(9, COMPOSER)
            self.assertTrue(watch.unseen(SEAT, "codex", "\n".join(clipped) + "\n"))
            self.assertEqual((look("clipped", COMPOSER), look("counting")), ("working", "needs you"))
            set_frame(4, clipped)
            self.assertEqual(look("clipped", clipped), "needs you")
            prompt(9950)                    # new prompt (even earlier on clock rollback) isolates old id
            self.assertEqual((state()["word"], look("counting"), look("clipped", clipped)),
                             ("working", "needs you", "working"))
            watch.seat_write(SEAT, unasked={"text": "Old?", "questions": [{"text": "Old?", "at": 9950, "id": ids[4]}]})
            self.assertEqual((look("counting"), look("clipped", clipped)), ("needs you", "working"))

    def test_same_turn_reply(self):
        clipped, ids = COMPOSER[:4], [codex.question_id("call_1", n) for n in range(3)]
        three = [WORKING, "• Queued follow-up inputs", "  ? 3 questions", "    shift+← to answer", *COMPOSER]
        self.status, seat, frame = "delivered", {"name": SEAT, "attached": False}, [None]
        look = lambda name, pane=None, **kw: self.looked(name, pane, **kw)[0]
        reply_msg = lambda qid, q, ans: "<send_user_message_question_reply>" + json.dumps([
            {"questionItemId": qid, "question": q, "answer": ans}]) + "</send_user_message_question_reply>"
        tmux = lambda *a, **_k: (frame[0] or (0, "")) if a[:2] == ("display-message", "-p") and "#{pane_height}" in a[4] else (0, "")

        def prompt(sid, tid, text):
            self.now += 1
            body = {"hook_event_name": "UserPromptSubmit", "prompt": text,
                    **({"session_id": sid} if sid else {}), **({"turn_id": tid} if tid else {})}
            at = looker.prompted(SEAT, text, "", "", "", json.dumps(body), lambda _: None, records=[])
            self.fact = watch.hook_facts(SEAT)
            return at

        def state(card=False):
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "pane_text", side_effect=AssertionError("no capture")):
                return watch.session_state(SEAT, now=self.now, session=seat, cfg=self.cfg,
                                           auth_out={}, gh_out={}, token_out={}, card=card)

        clock = lambda: self.now
        with patch.object(orch, "launch_pane", return_value="%7"), patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(config.time, "time", side_effect=clock), patch.object(watch.time, "time", side_effect=clock), \
                patch.object(notify.time, "time", side_effect=clock):
            first = prompt("acme", "turn_one", "Pick sizes")
            for qid, q in zip(ids, ("Which size?", "Which shape?", "Which colour?")):
                watch.keep(SEAT, q, question_id=qid)
            self.assertEqual(look("three", three, attached=True), "needs you")
            # Same-turn native reply advances the prompt latch stamp while keeping the remainder live.
            self.assertGreater(prompt("acme", "turn_one", reply_msg(ids[2], "Which colour?", "Blue")), first)
            notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[ids[2]])
            self.assertEqual((look("queued", attached=True), watch.seat_read(SEAT)["queued_questions"]), ("needs you", ids[:2]))
            frame[0] = (0, "<height 4>\n" + "\n".join(clipped) + "\n<height 4>")
            self.assertEqual((look("clipped", clipped), self.posts), ("needs you", []))
            self.assertEqual((look("clipped", clipped), self.posts, self.card_event()["question_ids"],
                              self.card_event()["question_rule"]),
                             ("needs you", ["🙋 Needs you · " + SEAT], ids[:2], notify.QUEUED_RULE))
            # Second same-turn reply narrows while clipped with no duplicate; a different native turn releases.
            prompt("acme", "turn_one", reply_msg(ids[1], "Which shape?", "Circle"))
            notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[ids[1]])
            self.assertEqual((state(True)["word"], state(True)["question_ids"], look("clipped", clipped), len(self.posts)),
                             ("needs you", [ids[0]], "needs you", 1))
            prompt("acme", "turn_two", "Next task")
            self.assertEqual((state()["word"], look("clipped", clipped)), ("working", "working"))
            # Conversation scoping, last-answer release, and missing conversation id all prevent stale revival.
            for idx, (sid, tid, last) in enumerate((("other", "turn_two", False), ("other", "turn_two", True), (None, "turn_two", False))):
                qid = codex.question_id(f"call_{idx + 2}", 0)
                watch.seat_write(SEAT, unasked=None), watch.keep(SEAT, f"Which item {idx}?", question_id=qid)
                self.assertEqual((look("counting", attached=True), look("clipped", clipped, attached=True)), ("needs you", "needs you"))
                prompt(sid, tid, reply_msg(qid, f"Which item {idx}?", "One") if last else "Other")
                last and notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[qid])
                self.assertEqual((state()["word"], look("clipped", clipped)), ("working", "working"))

    def tall_queue(self, *questions, height=9):
        self.status = "delivered"
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": ["acme", "first"]})
        self.enterContext(patch.object(orch, "launch_pane", return_value="%7"))
        self.frame = self.enterContext(patch.object(watch, "_pane_frame", return_value=(height, "\n".join(COMPOSER[:height]))))
        event = dict(CALL, session_id="acme", turn_id="first", tool_input={"questions": list(questions)})
        self.assertEqual(codex.ask(event), ALLOWED)
        return [codex.question_id(CALL["tool_use_id"], n) for n in range(len(questions))]

    def see(self, rows, attached=True, height=9):
        self.frame.return_value = height, "\n".join(rows)
        return self.looked("queue", rows, attached=attached)

    def test_a_card_open_and_taller_than_its_window(self):
        ids = self.tall_queue({"title": TITLE, "options": ["Yes", "No"]})
        pick = [*TOP, "  \x1b[1;7m› 1. Yes\x1b[0m", ""]
        begun = [*TOP, "  \x1b[1m\x1b[38;5;75m› 3. \x1b[0mq", ""]
        self.assertEqual(self.see(PANES["counting"])[0], "needs you")
        self.assertEqual(self.see(pick)[0], "needs you")
        self.assertEqual([self.see(begun, False)[0] for _ in range(3)], ["needs you"] * 3)
        self.assertEqual((self.posts, self.card_event()["question_ids"]), (["🙋 Needs you · " + SEAT], ids))
        self.assertEqual(self.see(COMPOSER)[0], "working")

    def test_open_before_the_first_look_and_gone_before_the_first_alert(self):
        self.tall_queue({"title": TITLE})
        self.assertEqual(self.see(TALL), ("needs you", TITLE))
        self.assertEqual(self.see([*TOP, "  q", ""]), ("needs you", TITLE))
        gone = "\n".join(COMPOSER)
        self.frame.return_value = 9, gone
        with patch.object(watch, "hook_facts", return_value=self.fact), patch.object(watch, "pane_text", return_value=gone):
            for _ in range(2):
                self.now += notify.CARD_WAIT + 1
                notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False})
        self.assertEqual((self.posts, notify._card_read(SEAT)["sent"]), ([], False))

    def test_card_opens_between_the_look_and_launch_capture(self):
        ids = self.tall_queue({"title": TITLE})
        self.assertEqual(self.see(PANES["counting"])[0], "needs you")
        self.frame.return_value = 9, "\n".join(TALL)
        capture = lambda seat: "\n".join(TALL if seat.get("pane") else PANES["counting"])
        with patch.object(watch, "hook_facts", return_value=self.fact), patch.object(watch, "pane_text", side_effect=capture):
            live = watch.live_state({"name": SEAT}, "codex", now=self.now)
        self.assertEqual(live["queued_questions"], ids)
        self.assertEqual([self.see(TALL, False)[0] for _ in range(3)], ["needs you"] * 3)
        self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (1, ids))

    def test_tall_card_after_a_late_reply(self):
        # Only the unseen end differs. The last visible count still stands until the reply names one.
        ids = self.tall_queue({"title": TITLE.replace("no replacement", "a replacement")}, {"title": TITLE})
        for rows in PANES["queued"], PANES["counting"], TALL, TALL:
            self.assertEqual(self.see(rows)[0], "needs you")
        self.assertEqual(watch.seat_read(SEAT)["queued_group"], {"question_ids": ids, "drawn": 1})
        notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=ids[:1])
        self.assertEqual([self.see(TALL, False) for _ in range(3)], [("needs you", TITLE)] * 3)
        self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (1, ids[1:]))

    def test_tall_card_after_a_skip_without_a_receipt(self):
        other = TITLE.replace("old pages", "old links")
        ids = self.tall_queue({"title": TITLE}, {"title": other})
        self.see(PANES["queued"])
        self.assertEqual(self.see(TALL), ("needs you", TITLE))
        next_card = [row.replace("old pages", "old links") for row in TALL]
        self.assertEqual([self.see(next_card, False) for _ in range(3)], [("needs you", other)] * 3)
        self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (1, ids[1:]))

    def test_short_window_grows_with_the_card_open(self):
        self.tall_queue({"title": TITLE}, height=4)
        self.assertEqual(self.see(COMPOSER[:4], height=4)[0], "needs you")
        self.assertEqual(self.see(TALL), ("needs you", TITLE))
        bar = [row.replace("›", "▌") for row in PANES["worked-on"]]
        self.assertEqual([self.see(bar, False)[0] for _ in range(2)], ["working"] * 2)
        self.assertEqual(self.posts, [])

    def test_skip_clipped(self):
        receipt = codex.prepare(SEAT, self.root, None)
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "blocks": 0})
        clipped = COMPOSER[:4]
        frame = (0, "<height 4>\n" + "\n".join(clipped) + "\n<height 4>")
        tmux = lambda *a, **_kw: frame if a[:2] == ("display-message", "-p") and "#{pane_height}" in a[4] else (0, "")

        def skip(title, full=False):
            rows = ["", f"  \x1b[38;5;75m{title}\x1b[39m", "  \x1b[1;7m› 1. Yes\x1b[0m", ""]
            if full:
                rows = [BODY[0], "  1 of 3", *rows, "    2. No", PANES["open"][-1]]
            save = codex.skip_observer(SEAT, lambda: "\n".join(rows) + "\n", receipt)()
            self.assertIsNotNone(save)
            save()

        def state():
            return watch.session_state(SEAT, now=self.now, session={"name": SEAT, "attached": False},
                                       cfg=self.cfg, auth_out={}, gh_out={}, token_out={}, card=True)

        def check_clip(titles, ids):
            unasked = watch.seat_read(SEAT)["unasked"]
            self.assertEqual(self.looked("clipped", clipped, attached=True), ("needs you", notify.ALSO.join(titles)))
            for n, title in enumerate(titles):
                card = state()
                self.assertEqual((card["word"], card["reason"], card["question_ids"]),
                                 ("needs you", notify.ALSO.join(titles[n:]), ids[n:]))
                skip(title)
            self.assertEqual(state()["word"], "working")
            self.assertEqual(watch.seat_read(SEAT)["unasked"], unasked)

        with patch.object(orch, "launch_pane", return_value="%7"), patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(watch, "hook_facts", return_value=self.fact):
            ids = [codex.question_id("call_1", n) for n in range(3)]
            for title, qid in zip(("A?", "B?", "C?"), ids):
                watch.keep(SEAT, title, question_id=qid)
            three = [WORKING, BODY[0], "  ? 3 questions", "    shift+← to answer", *COMPOSER]
            self.looked("three", three, attached=True)
            self.assertEqual(watch.seat_read(SEAT)["queued_questions"], ids)
            skip("A?", full=True)
            self.looked("queued", attached=True)
            self.assertEqual(watch.seat_read(SEAT)["queued_group"], {"question_ids": ids, "drawn": 2})
            check_clip(["B?", "C?"], ids[1:])

            watch.seat_write(SEAT, unasked=None)
            single = codex.question_id("call_2", 0)
            watch.keep(SEAT, "D?", question_id=single)
            self.looked("counting", attached=True)
            check_clip(["D?"], [single])

    def test_delayed_reply(self):
        clipped, frame, ids = COMPOSER[:4], [None], []
        queue = lambda n: [WORKING, "• Queued follow-up inputs", f"  ? {n} questions", "    shift+← to answer", *COMPOSER]
        tmux = lambda *a, **_k: frame[0] if a[:2] == ("display-message", "-p") and "#{pane_height}" in a[4] else (0, "")
        self.status, look = "delivered", lambda name, pane=None, **kw: self.looked(name, pane, **kw)[0]
        keep = lambda *ns: [watch.keep(SEAT, f"Which item {n}?", question_id=ids[n]) for n in ns]
        draw = lambda n: self.assertEqual(look("queue", queue(n), attached=True), "needs you")
        reply = lambda *ns: notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[ids[n] for n in ns])
        # After three confirmed, none comes back with a fourth id pending at the smaller capture or kept
        # since, no reply, a reply recorded before it, more drawn since, the whole composer or controls
        # in the frame; two drawn before the reply to the third is recorded, the last, keep both.
        cases = ((lambda: (keep(3), draw(2), reply(2, 3)), clipped, 4), (lambda: (draw(2), keep(3), reply(1, 2)), clipped, 4),
                 (lambda: draw(2), clipped, 4), (lambda: (reply(2), draw(1), reply(0)), clipped, 4),
                 (lambda: (draw(1), draw(2), reply(2)), clipped, 4), (lambda: (draw(2), reply(2)), COMPOSER, 9),
                 (lambda: (draw(2), reply(2)), PANES["open-last"], 7), (lambda: (draw(2), reply(2)), clipped, 4))
        with patch.object(orch, "launch_pane", return_value="%7"), patch.object(orch, "tmux_out", side_effect=tmux):
            for call, (steps, rows, height) in enumerate(cases):
                ids[:] = [codex.question_id(f"call_{call}", n) for n in range(4)]
                watch.seat_write(SEAT, unasked=None), keep(0, 1, 2), draw(3), steps()
                frame[0] = (0, f"<height {height}>\n" + "\n".join(rows) + f"\n<height {height}>")
                self.assertEqual((look("short", clipped), self.posts), ("needs you" if call == 7 else "working", []), call)
            self.assertEqual((look("short", clipped), self.posts, self.card_event()["question_ids"],
                              self.card_event()["question_rule"]),
                             ("needs you", ["🙋 Needs you · " + SEAT], ids[:2], notify.QUEUED_RULE))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CodexQueueNavigation(name)
                              for name in loader.getTestCaseNames(CodexQueueNavigation)
                              if name in vars(CodexQueueNavigation))


if __name__ == "__main__":
    unittest.main()
