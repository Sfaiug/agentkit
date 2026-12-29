"""A Codex or Muse card record of any other shape than the one the harness writes (Codex 0.163's
in tests/test_codex_question_cards.py, Muse 1.4.12's in
tests/test_key_muse_native_question_after_new.py) answers nothing: the done check would take
its answer for the owner's words.
"""

import copy
import json
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, harness, notify, orch, questions, watch
from agentkit.harness import claude, codex, grokbuild, muse

QUESTION, CHOICES, ANSWER = "Which layout?", ["Compact", "Tabbed"], "Tabbed"
READ = [{"question": QUESTION, "answer": ANSWER,
         "choices": [{"label": label, "description": ""} for label in CHOICES]}]


def codex_card(call, options=CHOICES):
    """`options` None asks with no options key, as Codex 0.179's free-text card does."""
    reply = "<send_user_message_question_reply>\n" + json.dumps([{
        "answer": ANSWER, "question": QUESTION,
        "questionItemId": json.dumps(["request_user_input_async", call, 0])}]) + (
        "\n</send_user_message_question_reply>")
    return [{"timestamp": "2026-11-05T10:00:00Z", "type": "response_item", "payload": {
                "type": "function_call", "name": "request_user_input_async", "call_id": call,
                "arguments": json.dumps({"questions": [{"title": QUESTION, **(
                    {} if options is None else {"options": options})}]})}},
            {"timestamp": "2026-11-05T10:01:00Z", "type": "event_msg", "payload": {
                "type": "item_completed", "item": {"type": "UserMessage", "content": [
                    {"type": "text", "text": reply}]}}}]


REQUEST = {"kind": "user_input_prompt_requested", "prompt_id": "acme-prompt",
           "tool_call_id": "acme-call", "tool_name": "request_user_input", "questions": [
               {"id": "layout", "header": "Layout", "question": QUESTION,
                "options": [{"label": label} for label in CHOICES]}]}


def muse_card(request, **settled):
    events = [request, {"kind": "user_input_prompt_settled", "prompt_id": "acme-prompt",
                        "tool_call_id": "acme-call", "outcome": "answered",
                        "answers": [{"id": "layout", "selected_label": ANSWER}], **settled}]
    return [{"schema_version": 1, "stream": {"kind": "session", "id": "acme-thread"},
             "record_type": "event", "recorded_at": 1_762_336_800_000_000 + n,
             "payload": {"kind": "run", "run_id": "acme-run", "event": event}}
            for n, event in enumerate(events)]


def changed(**change):
    """REQUEST with its question's `change`s, `option` its first option's."""
    request = copy.deepcopy(REQUEST)
    question = request["questions"][0]
    question["options"][0].update(change.pop("option", {}))
    question.update(change)
    return request


class CardAnswerShapes(Sandbox):
    def read(self, name, module, reader, rows, left=False):
        """`answers` of that harness, its record the JSON lines `rows`, without their times."""
        log = self.root / "record.jsonl"
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with patch.object(module, reader, return_value=[str(log)] if reader == "read_by" else str(log)):
            return [{key: value for key, value in answer.items() if key != "at"}
                    for answer in harness.load(name).answers({}, None, "acme-thread", left)]

    def test_codex_reads_a_card_its_call_names(self):
        self.assertEqual(self.read("codex", codex, "transcript", codex_card("call-acme")), READ)
        for call in (None, 42, False):
            with self.subTest(call=call):
                self.assertEqual(self.read("codex", codex, "transcript", codex_card(call)), [])
        for options in ({}, "", [42]):
            with self.subTest(options=options):
                self.assertEqual(self.read("codex", codex, "transcript",
                                           codex_card("call-acme", options)), [])

    def test_a_dialog_after_an_answered_one_gets_an_alert_of_its_own(self):
        """In Codex's Plan mode and Muse, whatever the seat asked beside them. A reply to a queued card
        of Codex's says which it answers, and a harness that lists its open dialogs which are left."""
        call = {"name": "request_user_input", "call_id": "acme"}
        plan_card = [{"type": "response_item", "payload": {**call, **row}} for row in (
            {"type": "function_call", "arguments": json.dumps({"questions": [{"id": "a", "question": QUESTION}]})},
            {"type": "function_call_output", "output": json.dumps({"answers": {"a": {"answers": [ANSWER]}}})})]
        dialog = {"word": "needs you", "reason": "asking", "question": True}
        chat = {**dialog, "reason": "Which branch?", "question_source": "chat"}
        for name, module, reader, card, listed, own in (
                ("codex", codex, "transcript", plan_card, None, 1), ("muse", muse, "session_log", muse_card(REQUEST), None, 1),
                ("codex", codex, "transcript", codex_card("acme"), None, 0), ("muse", muse, "session_log", muse_card(REQUEST), [], 0)):
            seat, log, now, posts = f"{name}-{own}", self.root / "record.jsonl", time.time(), []
            config.save_session(self.cfg, seat, "opus", ["astra"], {"cwd": str(self.root)})
            notify.record(seat, "needs", chat["reason"], time=now - 1)
            with self.subTest(seat), patch.object(module, reader, return_value=str(log)), \
                    patch.object(harness.Harness, "forms", return_value=listed), \
                    patch.object(notify, "conversation_of", return_value=(harness.load(name), {}, None, "acme")), \
                    patch.object(orch, "tmux_out", return_value=(0, "")), \
                    patch.object(watch, "session_state") as state, \
                    patch.object(notify, "post", side_effect=lambda payload, files, message, receipt:
                                 posts.append(payload) or receipt.update(status="disabled") or 0):
                # Each dialog opens as the one before is answered, no tick seeing the work between: the
                # first before any alert, the second after one. An alert for the seat's own question
                # stands for the dialogs beside it, and is not repeated after them.
                for tick, answered, shown, sent in (
                        (180, 170, dialog, 1), (360, 170, dialog, 1), (720, 710, dialog, 1), (900, 710, dialog, 1 + own),
                        (1080, 710, dialog, 1 + own), (1260, 710, chat, 1 + own), (1440, 710, chat, 2 + own),
                        (1620, 1610, dialog, 2 + own), (1800, 1610, dialog, 2 + own), (1980, 1970, chat, 2 + own)):
                    state.side_effect = lambda *_a, **_kw: {**shown, "since": now + 100}
                    log.write_text("".join(json.dumps({**row, "timestamp": now + answered, "recorded_at": int((now + answered) * 1e6)}) + "\n" for row in card))
                    with patch.object(time, "time", return_value=now + tick):
                        notify.answer_typed()
                        notify.transition(seat, now=now + tick)
                    self.assertEqual(len(posts), sent, tick)
                self.assertEqual(questions.pending(seat), [chat["reason"]])     # no dialog's answer is its

    def test_a_question_left_on_an_answered_card_is_told_only_when_asked_for(self):
        """What a turn's end asks for again; to every other reader the owner said nothing to it."""
        left, options = "Which colour?", [{"label": label} for label in CHOICES]
        card = [{"id": "a", "question": QUESTION, "options": options}, {"id": "b", "question": left, "options": options}]
        plan = {"type": "response_item", "timestamp": "2026-11-05T10:00:00Z"}
        named = {"name": "request_user_input", "call_id": "acme"}
        codex_plan = lambda answers: [{**plan, "payload": {**named, **row}} for row in (
            {"type": "function_call", "arguments": json.dumps({"questions": card})},
            {"type": "function_call_output", "output": json.dumps({"answers": answers})})]
        claude_card = [{"type": "assistant", "message": {"content": [
                            {"type": "tool_use", "id": "acme", "name": "AskUserQuestion", "input": {}}]}},
                       {"type": "user", "timestamp": "2026-11-05T10:01:00Z",
                        "message": {"content": [{"type": "tool_result", "tool_use_id": "acme"}]},
                        "toolUseResult": {"questions": card, "answers": {QUESTION: ANSWER}}}]
        grok_card = [{"method": "session/update", "timestamp": 1_794_045_600, "params": {
            "sessionId": "acme-thread", "update": {"toolCallId": "acme", **update}}} for update in (
                {"sessionUpdate": "tool_call", "rawInput": {"questions": card},
                 "_meta": {"x.ai/tool": {"name": "ask_user_question"}}},
                {"sessionUpdate": "tool_call_update", "status": "completed", "rawOutput": {"UserAnswered": {
                    "message": f'"{QUESTION}"="{ANSWER}"'.join(grokbuild.ANSWERED)}}})]
        picked = {"a": {"answers": [ANSWER]}}
        for name, module, reader, rows in (
                ("claude", claude, "read_by", claude_card), ("grokbuild", grokbuild, "read_by", grok_card),
                ("codex", codex, "transcript", codex_plan(picked)),
                ("codex", codex, "transcript", codex_plan({**picked, "b": {"answers": []}}))):
            with self.subTest(name):
                self.assertEqual(self.read(name, module, reader, rows), READ)
                self.assertEqual(self.read(name, module, reader, rows, True),
                                 [*READ, {**READ[0], "question": left, "answer": ""}])

    def test_free_text(self):
        self.assertEqual(self.read("codex", codex, "transcript", codex_card("call-acme", None)),
                         [{"question": QUESTION, "answer": ANSWER, "choices": []}])

    def test_muse_reads_a_request_user_input_card_in_words(self):
        self.assertEqual(self.read("muse", muse, "session_log", muse_card(REQUEST)), READ)
        for shape, given, answer in (
                ("several picked", {"selected_labels": CHOICES}, "Compact\nTabbed"),
                ("none of them, with a note", {"free_text": "None of the above", "note": "Wide"},
                 "None of the above\nWide")):
            with self.subTest(shape):
                rows = muse_card(REQUEST, answers=[{"id": "gone"}, {"id": "layout", **given}])
                self.assertEqual(self.read("muse", muse, "session_log", rows),
                                 [{**READ[0], "answer": answer}])
        for given in ({"selected_labels": CHOICES, "note": []},
                      {"free_text": "Wide", "note": False},
                      {"selected_labels": [ANSWER, 42]}, {"selected_labels": ANSWER},
                      {"selected_labels": ANSWER, "free_text": "Compact"},
                      {"selected_label": ANSWER, "free_text": "Compact"}):
            with self.subTest(malformed=given):
                rows = muse_card(REQUEST, answers=[
                    {"id": "layout", **given}, {"id": "layout", "selected_label": ANSWER}])
                self.assertEqual(self.read("muse", muse, "session_log", rows), READ)
        for shape, rows in {
                "nothing picked of several": muse_card(REQUEST, answers=[
                    {"id": "layout", "selected_labels": []}]),
                "another tool": muse_card({**REQUEST, "tool_name": "another_tool"}),
                "an unnamed card": muse_card({**REQUEST, "prompt_id": None}, prompt_id=None),
                **{f"a question id {name!r}": muse_card(changed(id=name), answers=[
                    {"id": name, "selected_label": ANSWER}]) for name in (None, 42, False)},
                **{f"options {options!r}": muse_card(changed(options=options))
                   for options in ({}, "")},
                "a question not in words": muse_card(changed(question=None)),
                "a choice not in words": muse_card(changed(option={"label": 42})),
                "a description not in words": muse_card(changed(option={"description": []})),
                "nothing picked": muse_card(REQUEST, answers=[]),
                "a blank pick": muse_card(REQUEST, answers=[{"id": "layout",
                                                             "selected_label": " "}]),
                "an Esc": muse_card(REQUEST, outcome="interrupted")}.items():
            with self.subTest(shape):
                self.assertEqual(self.read("muse", muse, "session_log", rows), [])


if __name__ == "__main__":
    unittest.main()
