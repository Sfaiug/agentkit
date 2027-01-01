"""What the owner types into a seat's turn after it asked answers its question.

Offline: a sandbox HOME, a fake seat harness, Discord off.
"""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, history, notify, orch, questions, turn_end, watch

SEAT = "fix-api"
QUESTION = "Which schema should acme use? The parser reads both; v2 drops the legacy fields."
LATER = "Ship the parser today? It needs the schema first."
INBOX = "Merge acme#7? yes/no"


class Harness:
    """A seat's harness, as notify sees it: one conversation and the owner's messages in it."""
    name = "claude"
    reads_messages, names_answered = True, False

    def __init__(self):
        self.said, self.dialogs = [], []

    def forms(self, record, cwd, conversation):
        return None

    def answers(self, record, cwd, conversation, left=False):
        return [{"at": at, "question": question, "answer": answer, "choices": [{"label": "v1"}, {"label": "v2"}]}
                for at, *asked in self.dialogs for question, answer in asked if left or answer]

    def conversation(self, record, cwd):
        return "c1"

    def user_messages(self, record, cwd, conversation, *, seat=None, after=None):
        return [{"at": at, "text": "words"} for at in self.said if after is None or at > after]


class AnswerTypedIntoTurn(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.harness, self.logs = Harness(), []
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_SESSION": SEAT, "AGENTKIT_DISCORD_WEBHOOK": "off", "AK_NOTIFY_SINK": "off",
            "AK_RUN_ROLE": ""}))
        self.stack.enter_context(patch.object(orch, "seat_plugin", lambda record, **_kw: self.harness))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(orch, "listing", return_value=[
            {"name": SEAT, "attached": False}]))

    def asks_at(self, at, *command, kept=QUESTION):
        with patch.object(watch.time, "time", return_value=at):
            self.assertTrue(notify.main(["needs", *command]) == 0 if command
                            else notify.keep_back(SEAT, kept))

    def turn_ends_at(self, at):
        """The turn ends, and a look finds it over and asks what it kept back."""
        with patch.object(watch.time, "time", return_value=at):
            watch.turn_ended(SEAT)
        with notify.session_lock(SEAT) as held:
            self.assertTrue(notify.ask_kept(held, ended=True))

    def tick_at(self, at):
        with patch.object(notify.time, "time", return_value=at), \
                patch.object(watch.time, "time", return_value=at):
            notify.answer_typed(log=self.logs.append)

    def stalled(self):
        with watch.state_lock():
            state = watch.load_state()
            state["stalls"][SEAT] = {"signature": "API Error", "since": 900.0, "told": 950.0}
            watch._write_state(state)

    def test_their_answer_typed_into_the_turn_answers_it_as_their_prompt_would(self):
        self.stalled()
        self.asks_at(1000.0)
        self.harness.said = [900.0, 1200.0]     # 900: the prompt that began the turn
        self.turn_ends_at(1300.0)
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)     # asked at the turn's end
        self.tick_at(1310.0)
        self.assertIsNone(notify.last(SEAT))    # answered: no needs you, and the card pass sends none
        notice = notify.last(SEAT, include_seen=True)
        self.assertEqual((notice["said_at"], notice["time"], notice["answered_at"]),
                         (1000.0, 1300.0, 1310.0))
        self.assertEqual([(kind, waited) for _, kind, waited in history.owner(0, 2000)],
                         [("asked", None), ("answered", 10.0)])
        self.assertEqual(watch.load_state()["stalls"], {})      # the latch it held is let go
        self.assertEqual(self.logs, [f"{SEAT}: its question was answered in the turn it was asked in"])

    def test_a_message_from_before_the_question_answers_nothing(self):
        self.asks_at(1000.0)
        self.harness.said = [900.0, 990.0]
        self.turn_ends_at(1300.0)
        self.tick_at(1310.0)
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)
        self.assertNotIn("answered_at", notify.last(SEAT))
        config.write_latch(config.notify_path(SEAT), {"session": SEAT, "kind": "needs", "text": QUESTION})
        self.tick_at(1320.0)
        self.assertEqual(questions.pending(SEAT, 990.0), [QUESTION])    # undated, it may be the newer

    def test_a_message_between_two_standing_questions_answers_the_one_before_it(self):
        self.asks_at(1000.0)
        with patch.object(notify.time, "time", return_value=1100.0), \
                patch.dict(os.environ, {"AGENTKIT_SESSION": "inbox"}):
            self.assertEqual(notify.main(["needs", "--session", SEAT, INBOX]), 0)
        self.harness.said = [1050.0]
        self.turn_ends_at(1300.0)
        self.assertEqual(notify.last(SEAT)["said_at"], 1100.0)
        self.tick_at(1310.0)
        self.assertEqual(notify.last(SEAT)["text"], INBOX)
        self.harness.said.append(1200.0)
        self.tick_at(1320.0)
        self.assertIsNone(notify.last(SEAT))

    def test_a_question_asked_while_their_messages_are_read_still_stands(self):
        self.asks_at(1000.0)
        self.turn_ends_at(1100.0)

        def read_messages(*args, **kw):
            with patch.object(notify.time, "time", return_value=1250.0):
                self.assertTrue(notify.keep_back(SEAT, LATER))
            return [{"at": 1200.0, "text": "Use v2."}]
        self.harness.user_messages = read_messages
        self.tick_at(1300.0)
        # kept back for its own turn's end, which their message came before
        self.assertEqual([q["text"] for q in watch.questions_kept(
            watch.seat_read(SEAT).get("unasked"))], [LATER])
        self.assertIsNone(notify.last(SEAT))    # the first, said before it, is answered

    def test_a_question_still_kept_back_waits_for_the_look_that_asks_it(self):
        self.asks_at(1000.0)
        self.harness.said = [1200.0]
        card = {"word": "needs you", "since": 1100.0, "episode": "acme"}    # its dialog, on the screen
        config.write_latch(config.card_path(SEAT), card)
        self.tick_at(1250.0)                    # the turn still runs: nothing stands to answer
        self.assertEqual(notify._card_read(SEAT), card)
        self.assertEqual([q["text"] for q in watch.questions_kept(
            watch.seat_read(SEAT).get("unasked"))], [QUESTION])
        self.turn_ends_at(1300.0)
        self.tick_at(1310.0)
        self.assertIsNone(notify.last(SEAT))

    def test_a_prompt_waits_for_its_own_message_not_an_older_one(self):
        self.asks_at(1000.0, QUESTION)
        self.asks_at(1150.0, LATER)
        self.harness.said = [1100.0]
        with patch.object(notify.time, "sleep", side_effect=lambda _: self.harness.said.append(1200.0)):
            self.assertIs(notify.answer_written(SEAT, 1210.0, wait=60), True)
        self.assertEqual(questions.pending(SEAT), [])

    def test_one_asked_again_after_their_answer_is_a_new_one(self):
        self.asks_at(1000.0, QUESTION)
        self.harness.said = [1200.0]            # which no look has read
        self.asks_at(1250.0, QUESTION)
        self.assertEqual([kind for _, kind, _ in history.owner(0, 2000)], ["asked", "answered", "asked"])

    def stops(self, said="Done."):
        config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": 950.0})
        with patch.object(notify, "session_lock", side_effect=AssertionError("it waits")):
            return turn_end.held(SEAT, {"last_assistant_message": said}, [])

    def test_a_turn_ends_without_asking_again_what_they_answered_by_typing_into_it(self):
        """The look that records the answer may come only after the stop."""
        config.plan_path(SEAT).write_text("- [ ] finish acme\n")
        for command in ((QUESTION,), ()):       # by command, or on a card
            with self.subTest(command=command):
                self.harness.said = [900.0]
                self.asks_at(1000.0, *command)
                self.assertIn(QUESTION, self.stops())
                self.harness.said.append(1200.0)
                for said in ("Done.", f"You chose v2. {QUESTION}"):     # nor does it end the turn
                    self.assertEqual(self.stops(said), turn_end.REASON)
                self.asks_at(1250.0, LATER)
                back = self.stops()
                self.assertIn(LATER, back)
                self.assertNotIn(QUESTION, back)
                if not command:
                    self.turn_ends_at(1300.0)
                self.tick_at(1310.0)
                self.assertEqual(questions.pending(SEAT), [LATER])
                self.harness.said.append(1320.0)
                self.tick_at(1330.0)
                self.assertEqual(questions.pending(SEAT), [])

    def test_a_turn_ends_without_asking_again_what_they_answered_in_a_dialog(self):
        """The look its answer's hook began may still wait for a lock: the stop reads what it will
        record.  An answer settles each copy asked before it, and what a reopened seat asked first,
        but nothing its own card asked too and got no answer to.  So it is whether that look comes
        before the turn's end asks what was kept, after it, or never, as no hook heard the answer."""
        config.plan_path(SEAT).write_text("- [ ] finish acme\n")
        stands = lambda at: (self.asks_at(at), self.turn_ends_at(at + 10))
        command = lambda at: self.asks_at(at, f"{QUESTION} Options: v1, v2.")
        other = lambda at: self.asks_at(at, kept=LATER)
        reopened = lambda at: watch.seat_write(SEAT, asked_again=at)
        answered, unanswered = (QUESTION, "v2"), (QUESTION, "")

        def heard():
            for at, replies, card in notify.dialog_answers(SEAT):
                notify.answered(SEAT, at, replies=replies, asked=card)

        def ends():
            with patch.object(watch.time, "time", return_value=1400.0), notify.session_lock(SEAT) as held:
                watch.turn_ended(SEAT)
                notify.ask_kept(held, ended=True)

        def read():
            notify.answer_written(SEAT)

        for case, asked, dialog, left in (
                ("before", [(self.asks_at, 1000.0)], (990.0, answered), [QUESTION]),
                ("after", [(self.asks_at, 1000.0)], (1200.0, answered), []),
                ("put away", [(self.asks_at, 1000.0)], (1200.0, unanswered), [QUESTION]),
                ("asked anew", [(self.asks_at, 1000.0), (self.asks_at, 1250.0)], (1200.0, answered), [QUESTION]),
                ("shown twice", [(self.asks_at, 1000.0), (self.asks_at, 1100.0)], (1200.0, answered), []),
                ("twice on one card", [(self.asks_at, 1000.0)] * 2, (1200.0, answered, unanswered), [QUESTION]),
                ("both answered", [(self.asks_at, 1000.0)] * 2, (1200.0, answered, answered), []),
                ("standing", [(stands, 1000.0), (self.asks_at, 1100.0)], (1200.0, answered), []),
                ("by command", [(command, 1000.0), (self.asks_at, 1100.0)], (1200.0, answered), []),
                ("beside another", [(other, 1000.0), (self.asks_at, 1100.0)], (1200.0, answered, (LATER, "")), [LATER]),
                ("reopened", [(other, 1000.0), (reopened, 1050.0), (self.asks_at, 1100.0)], (1200.0, answered), [])):
            for order in ((heard, ends), (ends, heard), (ends, read)):
                with self.subTest(case, order=[step.__name__ for step in order]):
                    self.harness.dialogs = [dialog]
                    for ask, at in asked:
                        ask(at)
                    back = self.stops()
                    self.assertEqual([q for q in (QUESTION, LATER) if q in back], left)
                    for step in order:
                        step()
                    self.assertEqual(questions.pending(SEAT), left)
                    if left:        # written in the chat it stands, whatever was answered before
                        self.assertIn(left[0], self.stops())
                    notify.clear(SEAT)
                    watch.seat_write(SEAT, asked_again=None)
        self.assertGreaterEqual(min(waited for _, kind, waited in history.owner(0, 9e9) if kind == "answered"), 0)
        # one undated may be the newer, and a queued card is answered by its own reply alone
        for kept in ({"text": QUESTION}, {"text": QUESTION, "at": 1000.0, "id": "card"}):
            watch.seat_write(SEAT, unasked={"questions": [kept]})
            self.assertIn(QUESTION, self.stops())

    def test_a_question_kept_back_reads_the_conversation_only_for_answers_that_name_it(self):
        """A turn runs for hours, and each look at its seat read all that was ever said there."""
        self.asks_at(1000.0)
        for self.harness.names_answered in (False, True):
            with patch.object(self.harness, "user_messages", return_value=[]) as read:
                self.tick_at(1010.0)
            self.assertEqual(read.called, self.harness.names_answered)

    def test_what_they_type_after_a_stall_s_alert_ends_it_and_the_stall_it_dates(self):
        """Each row: that alert, when they typed (it was said at 955), the stall and the rate limit on record, and which of the three are left."""
        told, limit, event = {"since": 900.0, "told": 950.0}, {"line": "429", "at": 900.0, "told": 950.0}, f"stall:{SEAT}:900.0"
        for source, text, typed, stall, refusal, left in (
                ("stall:old-name:900.0", "stalled", 970.0, told, None, ""), (f"stuck:{SEAT}:900.0", "stuck", 970.0, {"since": 900.0}, None, ""),
                (event, "stuck", 970.0, {"since": 800.0, "told": 850.0}, limit, ""), (event, "stuck", 970.0, None, None, ""),
                (event, "stuck", 970.0, {"kind": "login", "since": 960.0}, {"line": "429", "at": 900.0}, "stall"),
                (event, "stalled", 940.0, told, limit, "alert stall limit"), (event, SEAT + watch.SAFETY_OFF, 970.0, told, None, "alert stall"),
                (f"auth:{SEAT}:claude:900.0", "logged out", 970.0, {**told, "kind": "auth"}, None, "alert stall")):
            tick = {**watch.load_state(), "stalls": {SEAT: stall} if stall else {}}      # as one under way holds it
            watch._write_state(tick)
            watch.seat_write(SEAT, usage_refusal=refusal)
            notify.record(SEAT, "needs", text, time=955.0, source=source, watcher=True)
            self.harness.said = [typed]
            self.tick_at(980.0)
            watch.save_state(tick)
            kept = {"alert": notify.last(SEAT), "stall": watch.load_state()["stalls"].get(SEAT), "limit": watch.seat_read(SEAT).get("usage_refusal")}
            self.assertEqual(" ".join(name for name, value in kept.items() if value), left, (source, typed, stall))

    def test_a_failed_read_or_write_leaves_the_stall_s_alert_to_the_next_look(self):
        """Each row: the call that fails once, and on which file."""
        other, limit = {"signature": "API Error", "since": 810.0, "told": 940.0}, {"line": "429", "at": 900.0, "told": 950.0}
        self.harness.said = [970.0]
        for owner, call, path in ((Path, "read_text", watch.state_path()), (Path, "replace", watch.state_path()),
                                  (os, "open", config.seat_state_path(SEAT)), (Path, "replace", config.seat_state_path(SEAT))):
            with self.subTest(call=call, path=path.name):
                self.stalled()
                watch._write_state({**watch.load_state(), "stalls": {**watch.load_state()["stalls"], "acme": other}})
                watch.seat_write(SEAT, usage_refusal=limit)
                notify.record(SEAT, "needs", "stalled", time=955.0, source=f"stall:{SEAT}:900.0", watcher=True)
                real = getattr(owner, call)

                def fails(first, *args, **kw):
                    if str(path) in (str(first), *map(str, args)):
                        raise OSError("transient")
                    return real(first, *args, **kw)
                tick, seat = watch.load_state(), config.seat_state_path(SEAT)
                with patch.object(owner, call, fails):
                    self.tick_at(980.0)
                whole = seat.read_bytes()
                seat.write_bytes(whole[:len(whole) // 2])
                self.tick_at(985.0)
                seat.write_bytes(whole)
                self.assertTrue(notify.last(SEAT))
                self.tick_at(990.0)
                if path == watch.state_path():      # nor does a tick's save bring back what it ended
                    with patch.object(owner, call, fails), self.assertRaises(OSError):
                        watch.save_state(tick)
                self.assertIsNone(notify.last(SEAT))
                self.assertEqual(watch.load_state()["stalls"], {"acme": other})
                self.assertIsNone(watch.seat_read(SEAT).get("usage_refusal"))

    def test_a_safety_check_s_alert_read_once_is_told_by_its_words(self):
        notify.record(SEAT, "needs", SEAT + watch.SAFETY_OFF, time=955.0, source="stall:old-name:900.0", watcher=True)
        alert = notify.last(SEAT)
        with patch.object(notify, "last", side_effect=[alert, None]):      # a second read fails
            watch.typed_past(SEAT, alert)
        self.assertEqual(notify.last(SEAT), alert)

    def test_a_harness_that_reads_no_messages_answers_nothing(self):
        self.asks_at(1000.0)
        self.harness.user_messages = lambda *args, **kw: (_ for _ in ()).throw(OSError("gone"))
        self.turn_ends_at(1300.0)
        self.tick_at(1310.0)
        self.assertEqual(notify.last(SEAT)["text"], QUESTION)


if __name__ == "__main__":
    unittest.main()
