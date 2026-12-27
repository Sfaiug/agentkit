"""Which question dialog is up in a conversation, by each harness's own record of it.

A Codex or Muse card record of any other shape than the one the harness writes (Codex 0.163's
in tests/test_codex_question_cards.py, Muse 1.4.12's in
tests/test_key_muse_native_question_after_new.py) answers nothing: the done check would take
its answer for the owner's words.
"""

import contextlib
import copy
import json
import sqlite3
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
import test_key_card_answers_antigravity as agy_cards
import test_key_card_answers_codex_plan as codex_cards
import test_key_card_answers_grok as grok_cards
from agentkit import harness
from agentkit.harness import antigravity, codex, grokbuild, muse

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
    def read(self, name, module, reader, rows):
        """`answers` of that harness, its record the JSON lines `rows`, without their times."""
        log = self.root / "record.jsonl"
        log.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with patch.object(module, reader, return_value=str(log)):
            return [{key: value for key, value in answer.items() if key != "at"}
                    for answer in harness.load(name).answers({}, None, "acme-thread")]

    def test_codex_reads_a_card_its_call_names(self):
        self.assertEqual(self.read("codex", codex, "transcript", codex_card("call-acme")), READ)
        for call in (None, 42, False):
            with self.subTest(call=call):
                self.assertEqual(self.read("codex", codex, "transcript", codex_card(call)), [])
        for options in ({}, "", [42]):
            with self.subTest(options=options):
                self.assertEqual(self.read("codex", codex, "transcript",
                                           codex_card("call-acme", options)), [])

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

    def dialogs(self, name, module, reader, rows):
        """`dialog` of that harness as each of the JSON lines `rows` is written, in JSON's types."""
        log, seen = self.root / "record.jsonl", []
        with patch.object(module, reader, return_value=str(log)):
            for n in range(len(rows)):
                log.write_text("".join(json.dumps(row) + "\n" for row in rows[:n + 1]))
                seen.append(harness.load(name).dialog({}, None, grok_cards.CONVERSATION))
        self.assertEqual(json.loads(json.dumps(seen)), seen)
        return seen

    def test_the_dialog_up_is_the_newest_asked_that_is_not_over(self):
        def row(kind, payload):
            return {"type": kind, "payload": payload}

        def plan(call):
            return (row("response_item", codex_cards.card(call, "layout", QUESTION)),
                    row("response_item", {"type": "function_call_output", "call_id": call, "output": "{}"}))
        first, second = plan("a"), plan("b")
        started = row("event_msg", {"type": "task_started"})
        self.assertEqual(self.dialogs("codex", codex, "transcript", [
            started, *first, *codex_card("async"), second[0], started]), [None, "a", None, None, None, "b", None])

        def muse_rows(call):
            rows = muse_card({**REQUEST, "tool_call_id": call})
            rows[1]["payload"]["event"]["tool_call_id"] = call
            return rows
        first, second = muse_rows("a"), muse_rows("b")
        a, b = ["acme-prompt", "a"], ["acme-prompt", "b"]
        self.assertEqual(self.dialogs("muse", muse, "session_log", [*first, *second]), [a, None, b, None])
        # one settled under a newer leaves the newer up
        self.assertEqual(self.dialogs("muse", muse, "session_log", [first[0], second[0], first[1]]), [a, b, b])

        first, second = (grok_cards.card(n, [grok_cards.DISMISSED], grok_cards.DECLINED) for n in (1, 2))
        self.assertEqual(self.dialogs("grokbuild", grokbuild, "read_by", [*first, second[0]]),
                         ["call-acme1", None, "call-acme2"])

        # agy's steps were only read with their cards over: how many are names the one up
        store = self.root / "conversation.db"
        with patch.object(antigravity, "store", return_value=store), \
                contextlib.closing(sqlite3.connect(store)) as db:
            db.execute(agy_cards.STEPS)
            seen = []
            for n, step in enumerate((agy_cards.card(agy_cards.PICKED, 100, picked=2), (132, b"", b""),
                                      agy_cards.card(agy_cards.SKIPPED, 200))):
                seen.append(harness.load("antigravity").dialog({}, None, "acme"))
                with db:
                    db.execute("INSERT INTO steps VALUES (?, ?, 3, ?, ?)", (n, *step))
            self.assertEqual([*seen, harness.load("antigravity").dialog({}, None, "acme")], [0, 1, 1, 2])


if __name__ == "__main__":
    unittest.main()
