"""Paging through Codex's expanded queued questions keeps the seat on `needs you`.

Codex 0.178.0 captures (blank rows omitted, names invented) across 105 down to 24 columns,
styled and plain, run through `test_codex_live_questions`'s sandbox and card pass.
"""

import unittest
from unittest.mock import patch

from test_codex_live_questions import BARE, COMPOSER, CodexLiveQuestions, PANES, SEAT, WORKING
from agentkit import notify, orch, watch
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


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(CodexQueueNavigation(name)
                              for name in loader.getTestCaseNames(CodexQueueNavigation)
                              if name in vars(CodexQueueNavigation))


if __name__ == "__main__":
    unittest.main()
