"""Codex's native questions read `needs you` while they are on its screen, its turn running on.

The panes are Codex 0.177.4's, captured on a real seat with blank rows left out and names
invented: `request_user_input_async` questions queued over the composer, and opened in its place.
Read through the look, the ladder and the card pass over the seat's `UserPromptSubmit` fact; a
sandbox HOME, a fixed clock, tmux and Discord faked; the keys that put one away go to a real tmux.
"""

import fcntl
import json
import os
import re
import shlex
import sys
import time
import unittest
from contextlib import ExitStack
from unittest.mock import DEFAULT, patch

from fixtures.sandbox import Sandbox
from agentkit import config, history, look, notify, orch, record, watch
from agentkit.harness import codex

SEAT = "fix-api"
TMUX_OUT = orch.tmux_out        # the real one, before any test mocks it
WORKING = "◦ Working (7s • esc to interrupt)"
COMPOSER = ["─" * 59, "› Ask Codex to do anything", "─" * 59,
            "  GPT-6.3-Astra medium · ~/code · Test native question UI",
            "  ← for agents · ? for shortcuts"]
BARE = COMPOSER[1:2] + COMPOSER[3:]      # drawn without its rules, on another terminal
QUEUED = ["• Queued follow-up inputs", "  ? 2 questions", "    shift+← to answer"]
OPEN = ["• Queued follow-up inputs", "  Which shape?", "    1. Circle", "    2. Square",
        "  › 3. Other"]
HINT = "  enter submit   ^] skip   shift+→ main prompt"
PREV = HINT.replace("main prompt", "prev question")
WITH_MESSAGE = [QUEUED[0], "  ↳ Check changelog", "\x1b[2m  2 of 2\x1b[0m", *OPEN[1:]]
SECOND = {
    "last": [WORKING, "  2 of 2", *OPEN[1:], PREV],
    "queued messages": [WORKING, *WITH_MESSAGE, PREV, "  shift+← queued messages"],
    "26 columns": [*WITH_MESSAGE, "  enter submit   ^] skip", "  shift+→ prev question",
                   "  shift+← queued…"],
    "22 columns": ["  2 of 2", *OPEN[1:], "  enter submit", "  ^] skip", "  shift+→ prev…"],
    "14 columns": ["  2 of 2", "  Shape?", "  › 1. Box", "  enter…", "  ^] skip",
                   "  option…", "  shift+→…", "  shift+←…"],
    "scrollable": [WORKING, "  2 of 2", OPEN[1], "  › 1. Circle",
                   PREV.replace("skip", "skip   option 1/5")],
}
# a reply streaming in over them, as drawn: the status line gone, the footer offers esc
STREAMING = ["• Here are the draft notes.", "\x1b[2m• \x1b[0mQueued follow-up inputs",
             "\x1b[2m  ? \x1b[0;1m\x1b[38;5;75m1 question",
             "\x1b[0m    \x1b[1mshift+←\x1b[0;2m to answer", "─" * 42,
             "› Add the parser smoke check too", "─" * 42, "  GPT-6.3-Astra medium · ~/code…",
             "\x1b[39m  \x1b[1mtab\x1b[0m to queue message · \x1b[1mesc\x1b[0m to interrupt"]
TALL_STREAMING = [*STREAMING[:6], *["  and keep the tail check"] * 19, *STREAMING[6:]]
# a real 30-column composer whose streaming footer shortens to `tab to queue`
NARROW_RULE = "\x1b[38;5;244m" + "─" * 30
NARROW_COMPOSER = [NARROW_RULE, "\x1b[1m\x1b[39m›\x1b[0m Add a parser smoke check", NARROW_RULE,
                   "\x1b[39m  \x1b[38;5;223mGPT-5.5 default\x1b[39m · \x1b[38;5;151m~"
                   "\x1b[39m · \x1b[38;5;116mInspe…", "\x1b[39m  \x1b[1mtab\x1b[0m to queue"]
# a real streamed Markdown quote (including a bold count), not active controls
BOLD_QUOTE = ["  ? \x1b[1m\x1b[38;5;211m1 question · 16s", "\x1b[0m    shift+← to answer"]
PANES = {
    "counting": [WORKING, QUEUED[0], "  ? 1 question · 16s", QUEUED[2], *COMPOSER],
    "recounting": [WORKING, QUEUED[0], "  ? 2 questions · 9s", QUEUED[2], *BARE],
    "queued": [WORKING, *QUEUED, *COMPOSER],
    # a draft taller than any tail and the status line wrapped under them in a narrow pane
    "queued-drafting": [WORKING, *QUEUED, "─" * 42, "› For the checkout page, capitalize",
                        "  enter submit on its button", *["  and so on"] * 14, "─" * 42,
                        "  GPT-6.3-Astra medium · ~/code · Test", "  native question UI",
                        "  tab to queue message"],
    # the command list, or the mentions list with more below, that `/` and `@` open over the composer
    "queued-commands": [WORKING, *STREAMING[1:4], "\x1b[0m",
                        "\x1b[1;7m› /model     \x1b[0;7mchoose model\x1b[1m",
                        "\x1b[0m  /memories  \x1b[2mconfigure memory use\x1b[0m",
                        "─" * 42, "› /m", "─" * 42, "  GPT-6.3 Astra medium · ~/code"],
    "queued-mentions": [WORKING, *STREAMING[1:4], "\x1b[0m", "  Mentions", "",
                        "\x1b[1;7m› Image Gen   Skill", "\x1b[0m\x1b[38;5;75m↓\x1b[39m",
                        "  enter/tab insert · esc close · ↑/↓ se…",
                        "─" * 42, "› @", "─" * 42, "  GPT-6.3 Astra medium · ~/code"],
    "streaming": STREAMING,
    "streaming-drafting": TALL_STREAMING,
    "streaming-narrow": ["\x1b[2m• \x1b[0mHere are the draft notes.", *STREAMING[2:4],
                         *NARROW_COMPOSER],
    "streaming-recoloured": [*STREAMING[:2], "\x1b[2m  ? \x1b[0;1;36m1 question · 16s",
                             *STREAMING[3:]],
    "queued-jobs": ["◦ Waiting for background terminal (1m 02s • esc to interrupt)",
                    "  └ sleep 600", QUEUED[0], "  ? 1 question", QUEUED[2], *BARE],
    "open": [WORKING, *OPEN, HINT + "   shift+← next question"],
    "open-last": [WORKING, *OPEN, HINT],
    "open-styled": [WORKING, *OPEN, "\x1b[0m  \x1b[1menter\x1b[0;2m submit   ^] skip"
                    "   shift+→ main prompt"],
    "open-narrow": [WORKING, *OPEN, "  enter submit   ^] skip", "  shift+→ main prompt"],
    "worked-on": [WORKING, *COMPOSER],
}
NOT_ASKING = {
    "old transcript": [*QUEUED, "• Ran sleep 5", WORKING, *BARE],
    "old opened transcript": [*OPEN[1:], HINT, "• Ran sleep 5", WORKING, *BARE],
    "drafted quote": [WORKING, "› Why does it show", *QUEUED[1:], *BARE[1:]],
    "drafted hint": [WORKING, "› What is", HINT, *BARE[1:]],
    # a reply streaming them in plain ink, the footer offering esc as no status line does
    "streamed quote": ["› Show the queued questions", *QUEUED, COMPOSER[0], "› Tidy the parser",
                       COMPOSER[2], "  tab to queue message · esc to interrupt"],
    "streamed bold quote": [*STREAMING[:2], *BOLD_QUOTE, *STREAMING[4:]],
    "streamed bold quote above draft": [*STREAMING[:2], *BOLD_QUOTE, *TALL_STREAMING[4:]],
    "narrow streamed bold quote": ["\x1b[2m• \x1b[0mHere are the draft notes.", *BOLD_QUOTE,
                                   *NARROW_COMPOSER],
    "streamed bold quote after earlier controls": [
        *STREAMING[2:4], "• Answered earlier.", *STREAMING[1:2], *BOLD_QUOTE, *STREAMING[4:]],
    "streamed bold quote with styled draft copy": [
        *STREAMING[:2], *BOLD_QUOTE, *STREAMING[4:6], *STREAMING[2:4], *STREAMING[6:]],
    "streamed bold key without dim": [
        *STREAMING[:2], BOLD_QUOTE[0], "\x1b[0m    \x1b[1m\x1b[38;5;211mshift+←\x1b[0m to answer",
        *STREAMING[4:]],
    "continued work": PANES["worked-on"],
    "plain queued input": [WORKING, QUEUED[0], "  ↳ Also update the changelog",
                           "    alt+↑ edit", *COMPOSER],
}


# Codex's queue as 0.180.0 works it, a message waiting behind its cards: shift+← opens it at the card Escape left, else
# the first, and there the next card, and behind the last takes the message back, as it does where no card is left; ctrl+]
# skips the card shown, for the next or else the one before; shift+→ goes back; an open card hides the cursor until its
# text field is chosen.  The message's row is cut as in a pane of 21 columns.  `r` reads what it is to draw.  Its title
# says how many of those and of `.` it had, which card is open (less than none once the message is back), and which are left.
QUEUE = r"""import json, os, re, sys, tty
tty.setraw(0)
over, shut, opened, cards, place, typing, stood, told = [], [], [], [], 0, 0, 0, 0
while True:
    count = f"{len(cards)} question{'s' * (len(cards) > 1)}"
    rows = [row.replace("2 questions", count) for row in shut] if cards else ["    shift+← edit last"]
    rows = opened if place > 0 else rows
    print(end="\x1b[2J\x1b[H" + "\r\n".join(over + rows) + f"\x1b[{';'.join(map(str, typing or [99]))}H\x1b[?25{'lh'[typing != 0 or place < 1]}"
              f"\x1b]2;{told} {place} {' '.join(cards)}\a", flush=True)
    for key in re.findall(r"\x1b\[1;2[CD]|\x1b|\x1d|[r.]", os.read(0, 999).decode()):
        if key == "r":
            over, shut, opened, cards, place, typing, stood = json.load(open(sys.argv[1]))
        elif key == "\x1b" and place > 0:
            stood, place = place, 0
        elif key == "\x1d" and place > 0:
            del cards[place - 1]
            place = min(place, len(cards))
        elif key == "\x1b[1;2D":
            place, stood = -1 if place == len(cards) or place < 0 else place + 1 if place else max(stood, 1), 0
        elif key == "\x1b[1;2C" and place > 0:
            place -= 1
        told += key in "r."
"""


class CodexLiveQuestions(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "astra", ["astra"], {"cwd": str(self.root)})
        self.posts, self.now, self.status = [], 10000, "disabled"
        self.fact = {"session": SEAT, "event": "UserPromptSubmit", "kind": "", "text": "",
                     "at": self.now}

        def post(payload, files, message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status=self.status, message_id=str(len(self.posts)), webhook="sink")
            return 0
        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_SESSION": SEAT, "AGENTKIT_DISCORD_WEBHOOK": "off", "AK_NOTIFY_SINK": "off",
            "AK_RUN_ROLE": ""}))
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(orch, "listing", return_value=[
            {"name": SEAT, "attached": False}]))
        self.stack.enter_context(patch.object(
            watch, "seat_model", side_effect=lambda *_a, **_k: ("codex", "acme")))

    def looked(self, name, pane=None, attached=False, advance=notify.CARD_WAIT, **how):
        """The seat's word and reason after a fresh look at that pane, then the card pass."""
        self.now += advance
        drawn = "\n".join(pane or PANES[name]) + "\n"
        with patch.object(watch.time, "time", return_value=self.now), \
                patch.object(watch, "hook_facts", return_value=self.fact), \
                patch.object(watch, "pane_text", return_value=drawn):
            answer = watch.announce_state({"name": SEAT, "attached": False}, cfg=self.cfg,
                                          look=True, auth_out={}, gh_out={}, token_out={})
            notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": attached}, **how)
        return answer["word"], answer["reason"]

    def test_what_a_take_back_leaves_has_a_minute_from_then(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        for *kinds, late in [(a, b, c) for a in ("chat", "card") for b in ("chat", "card") for c in (False, True)]:
            with self.subTest(kinds=kinds, late=late):
                self.posts.clear(), notify.clear(SEAT), self.looked("worked-on")
                drawn, panes, done = 0, ("worked-on", "counting", "queued"), {**notify._card_read(SEAT), "word": "done", "sent": True}
                for words, kind in zip(("Which size?", "Which shape?"), kinds):
                    drawn += kind == "card"
                    with notify.session_lock(SEAT):
                        (notify._said(SEAT, "needs", words) if kind == "chat" else
                         watch.keep(SEAT, words, question_id=codex.question_id(f"{kinds} {late} {words}", 0)))
                    self.assertEqual(self.looked(panes[drawn], advance=1)[0], "needs you")
                    self.now += 29
                if late:            # no card pass has seen the seat since it was done, and its alert went out
                    notify._card_write(SEAT, done)
                notify.main(["settled", "Which size?"])
                drawn -= kinds[0] == "card"
                self.assertEqual([self.looked(panes[drawn], advance=after) and len(self.posts) for after in (2, 57, 1)], [0, 0, 1])
                alerted = notify._card_read(SEAT)
                notify.main(["needs", "Which ink?"]), notify.main(["settled", "Which ink?"])        # its alert is out: nothing waits
                self.assertEqual(notify._card_read(SEAT), alerted)
        notify.clear(SEAT), watch.keep(SEAT, "Which ink?"), watch.keep(SEAT, "Which font?"), self.looked("worked-on"), self.looked("worked-on")
        notify.main(["settled", "Which ink?"])      # both kept back for its turn's end: it works on
        self.assertEqual(notify._card_read(SEAT)["word"], "working")
        stale = {**notify._card_read(SEAT), "word": "needs you", "since": self.now - 50, "sent": False}
        notify._card_write(SEAT, stale), watch.keep(SEAT, "Which ink?")
        notify.main(["settled", "Which ink?"])      # stale unsent card while working: left alone
        self.assertEqual(notify._card_read(SEAT), stale)

    def test_only_the_controls_codex_draws_ask(self):
        for name, rows in NOT_ASKING.items():
            self.assertEqual(self.looked(name, rows)[0], "working", name)
        self.assertEqual(self.posts, [])

    def test_its_questions_need_the_owner_while_drawn_and_page_once(self):
        # a run of the seat's own goes on meanwhile
        (config.RUNS / "acme-parser").mkdir(parents=True)
        record.save_state(config.RUNS / "acme-parser", {
            "run_id": "acme-parser", "state": "running", "launched_session": SEAT,
            "started_at": self.now, "finished_at": None})
        for name, reason in (("counting", "? 1 question · 16s"),
                             ("recounting", "? 2 questions · 9s"),
                             ("queued", "? 2 questions"), ("queued-jobs", "? 1 question"),
                             ("queued-drafting", "? 2 questions"),
                             ("queued-commands", "? 1 question"),
                             ("queued-mentions", "? 1 question"), ("streaming", "? 1 question"),
                             ("streaming-drafting", "? 1 question"),
                             ("streaming-narrow", "? 1 question"),
                             ("streaming-recoloured", "? 1 question · 16s"),
                             ("open", "enter submit ^] skip shift+→ main prompt shift+← next"
                                      " question"), ("open-narrow", "enter submit ^] skip"),
                             ("open-styled", "enter submit ^] skip shift+→ main prompt"),
                             ("open-last", "enter submit ^] skip shift+→ main prompt")):
            self.assertEqual(self.looked(name), ("needs you", reason), name)
        self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])
        # the last answered, or a later one skipped, and its turn works on
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(self.looked("open")[0], "needs you")
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])

    def test_second_question_pages_after_the_wait(self):
        for index, title in enumerate(("Which size?", "Which shape?")):
            watch.keep(SEAT, title, question_id=codex.question_id("call_1", index))
        with patch.object(orch, "launch_pane", return_value="%7"):
            for name, rows in SECOND.items():
                with self.subTest(name):
                    self.assertEqual(self.looked(name, rows)[0], "needs you")
                    self.assertEqual(self.posts, [])
                    self.assertEqual(self.looked(name, rows)[0], "needs you")
                    self.assertEqual(notify._card_read(SEAT)["word"], "needs you")
                    self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])
                self.looked("worked-on")
                self.posts.clear()

    def card_event(self):
        return notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"]))

    def mismatch_episode(self, posts, pane="counting"):
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual([self.looked(pane)[0] for _ in "ab"], ["needs you"] * 2)
        self.assertEqual((len(self.posts), notify.terminal_notice.call_count), (posts, posts))
        return self.card_event()

    def test_unchanged_mismatch(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        first, second = (codex.question_id("call_one", i) for i in range(2))
        watch.keep_questions(SEAT, [("Which shape?", first), ("Which shape?", second)])

        for posts, status in enumerate(("disabled", "pending", "delivered"), 1):
            self.status = status
            event = self.mismatch_episode(posts)
            self.assertEqual(event["status"], status)
            self.assertNotIn("question_ids", event)
        self.assertIsNone(self.mismatch_episode(3))
        self.assertIsNone(self.mismatch_episode(3, "open-last"))
        self.assertNotIn("delivered_question_ids", notify._card_read(SEAT))

        # A new call replaces one candidate. The same count now deserves another alert.
        notify.answered(SEAT, self.now, replies=[first])
        third = codex.question_id("call_two", 0)
        watch.keep(SEAT, "Which shape?", question_id=third)
        self.assertNotIn("question_ids", self.mismatch_episode(4))
        self.assertIsNone(self.mismatch_episode(4))
        self.looked("counting", wait=0)
        self.assertEqual(len(self.posts), 5)
        self.assertEqual(self.mismatch_episode(6, "queued")["question_ids"], [second, third])

    def test_reused_mismatch(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.status = "delivered"
        ids = [codex.question_id("call_one", i) for i in range(2)]
        for n in (1, 2):
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now,
                                                        "native_turn": ["acme", str(n)]})
            watch.keep_questions(SEAT, [("Which shape?", qid) for qid in ids])
            self.assertNotIn("question_ids", self.mismatch_episode(n))
            self.looked("worked-on")
            notify.answered(SEAT, self.now, replies=ids)

    def test_partial_queue(self):
        self.status = "delivered"
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        ids = [codex.question_id("call_one", i) for i in range(3)]
        watch.keep_questions(SEAT, [("Which shape?", qid) for qid in ids])
        # Partial draws of the same stable pending group alert once across count changes.
        event = self.mismatch_episode(1, "queued")
        self.assertEqual(("question_ids" in event, "drawn" in event["single_from"]), (False, False))
        for pane in ("queued", "counting", "queued"):
            self.assertIsNone(self.mismatch_episode(1, pane))
        self.assertEqual((self.looked("queued", wait=0)[0], len(self.posts), notify.terminal_notice.call_count), ("needs you", 2, 2))
        self.assertNotIn("question_ids", self.mismatch_episode(3, "open"))
        # A new call replaces one candidate.
        notify.answered(SEAT, self.now, replies=ids[:1])
        watch.keep(SEAT, "Which shape?", question_id=(fourth := codex.question_id("call_two", 0)))
        self.assertNotIn("question_ids", self.mismatch_episode(4, "queued"))
        three = [WORKING, QUEUED[0], "  ? 3 questions", QUEUED[2], *COMPOSER]
        self.assertEqual((self.looked("worked-on")[0], *[self.looked("three", three)[0] for _ in "ab"], len(self.posts),
                          self.card_event()["question_ids"]), ("working", "needs you", "needs you", 5, [*ids[1:], fourth]))

    def test_partial_redraw(self):
        self.status, ids = "delivered", [codex.question_id("call_one", i) for i in range(3)]
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        watch.keep_questions(SEAT, [("Which shape?", qid) for qid in ids])
        event = self.mismatch_episode(1, "queued")
        notify._write_event({**event, "single_from": {**event["single_from"], "drawn": 2}})
        self.assertEqual((self.looked("worked-on")[0], "drawn" in notify._card_read(SEAT)["delivered_single_from"]), ("working", False))
        for pane in ("counting", "queued"):
            self.assertIsNone(self.mismatch_episode(1, pane))
        notify._card_write(SEAT, {**notify._card_read(SEAT), "delivered_single_from": {**event["single_from"], "drawn": 2}})
        self.assertEqual((self.looked("counting")[0], self.card_event(), len(self.posts), notify.terminal_notice.call_count), ("needs you", None, 1, 1))
        notify.answered(SEAT, self.now, replies=ids[:1])
        watch.keep(SEAT, "Which shape?", question_id=codex.question_id("call_two", 0))
        self.assertNotIn("question_ids", self.mismatch_episode(2, "counting"))

    def test_mismatched_queue(self):
        first, second = codex.question_id("call_1", 0), codex.question_id("call_1", 1)
        watch.keep(SEAT, "Which size?", question_id=first)
        watch.keep(SEAT, "Which shape?", question_id=second)
        self.status = "delivered"
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))

        def delivery():
            self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
            event = self.card_event()
            self.assertEqual(event["status"], "delivered")
            return event

        self.assertNotIn("question_ids", delivery())
        self.assertEqual(len(self.posts), 1)
        notify.answered(SEAT, self.now, replies=[first])
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(delivery()["question_ids"], [second])
        self.assertEqual(len(self.posts), 2)

    def test_unsent_replacement(self):
        self.status = "delivered"
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        a, b, c, d = (codex.question_id(f"call_{n}", 0) for n in range(4))

        def show(*ids, advance=1):
            watch.seat_write(SEAT, unasked=None)    # history left no answered_at
            for qid in ids:
                watch.keep(SEAT, "Which shape?", question_id=qid)
            self.assertEqual(self.looked("counting" if len(ids) == 1 else "queued", advance=advance)[0],
                             "needs you")

        show(a)
        self.now += 59
        show(b)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.looked("queued", advance=58)[0], "needs you")  # count no longer confirms
        self.assertEqual(self.looked("counting", advance=1)[0], "needs you")
        self.assertEqual(self.posts, [])
        self.looked("counting", advance=1)
        self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (1, [b]))
        self.looked("counting")
        self.assertEqual(len(self.posts), 1)

        self.looked("worked-on")
        show(c)
        show(c, d, advance=59)
        show(d)     # both changes overlap the immediately preceding group
        self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (2, [d]))

    def test_lone_replacement(self):
        self.status, seat = "delivered", {"name": SEAT, "attached": False}
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        a, b, c, d, e, f = (codex.question_id(f"call_{n}", 0) for n in "abcdef")
        keep = lambda *ids: (watch.seat_write(SEAT, unasked=None),
                             [watch.keep(SEAT, f"Which {n}?", question_id=q) for n, q in enumerate(ids)])
        def run(fn, pane="counting"):
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "pane_text", return_value="\n".join(PANES[pane]) + "\n"):
                return fn()
        publish = lambda pane="counting", auth=None: run(lambda: watch.announce_state(
            seat, cfg=self.cfg, look=True, auth_out=auth or {}, gh_out={}, token_out={}), pane)["word"]
        poll = lambda pane="counting": self.assertEqual(run(
            lambda: notify.transition(SEAT, now=self.now, seat=seat), pane), 0)

        # Published lone replacement starts its hold at publication time (even with an earlier pass
        # `now`), leaves deferred clears queued, keeps replaced_at on repeat draws, holds at +59,
        # and delivers once at +60 without repeating.
        keep(a), self.assertEqual(self.looked("counting")[0], "needs you")
        watch.seat_write(SEAT, unasked=None)
        self.now += notify.CARD_WAIT
        poll("worked-on"), self.assertIsNone(self.card_event())
        self.now += 1
        keep(b)
        notify.record(SEAT, "needs", "Stuck: check sample.", watcher=True)
        with notify.session_lock(SEAT):
            notify.clear(SEAT, prefix="Stuck:", wait=False)
        clear_req, = notify.outbox().glob("*.clear")
        notice_path = config.notify_path(SEAT)
        saved_notice = notice_path.read_bytes()
        started = self.now
        def slow_pane(_seat):
            self.now = started + 5
            return "\n".join(PANES["counting"]) + "\n"
        with patch.object(watch, "hook_facts", return_value=self.fact), \
                patch.object(watch, "pane_text", side_effect=slow_pane):
            self.assertEqual(watch.announce_state(
                seat, cfg=self.cfg, look=True, now=started, auth_out={}, gh_out={}, token_out={})["word"], "needs you")
        pub = self.now
        self.assertEqual((pub, watch.seat_read(SEAT)["queued_questions"], notify._card_read(SEAT)["displayed"],
                          notify._card_read(SEAT).get("answered_at"), clear_req.exists(),
                          notice_path.read_bytes() == saved_notice, self.card_event(), len(self.posts)),
                         (started + 5, [b], {"ids": [b], "replaced_at": pub}, None, True, True, None, 0))
        clear_req.unlink(), notice_path.unlink()
        self.now += 30
        self.assertEqual((publish(), notify._card_read(SEAT)["displayed"]), ("needs you", {"ids": [b], "replaced_at": pub}))
        self.now = pub + notify.CARD_WAIT - 1
        poll(), self.assertEqual((self.card_event(), len(self.posts)), (None, 0))
        for self.now in (pub + notify.CARD_WAIT, pub + 2 * notify.CARD_WAIT):
            poll(), self.assertEqual((self.card_event()["question_ids"], len(self.posts)), ([b], 1))

        # So does the one left beside one its owner skipped.
        self.looked("worked-on"), keep(c), self.looked("counting")
        with codex._locked_receipt(codex.prepare(SEAT, self.root, None)) as receipt:
            receipt["skipped_questions"] = [c]
        self.now += 5
        watch.keep(SEAT, "Which other?", question_id=d)
        self.assertEqual((publish(), notify._card_read(SEAT)["displayed"]), ("needs you", {"ids": [d], "replaced_at": self.now}))

        # Busy lock, preflight look, login override, multi-id and unreadable card all skip cleanly.
        self.looked("worked-on"), keep(c), self.assertEqual(self.looked("counting")[0], "needs you")
        keep(d)
        self.now += 5
        with notify.session_lock(SEAT):
            self.assertEqual(publish(), "needs you")
        run(lambda: watch.live_state(seat, "codex", "\n".join(PANES["counting"]) + "\n", cfg=self.cfg))
        self.assertEqual(publish(auth={"codex": {"ok": False, "at": self.now}}), "needs you")
        keep(e, f), self.assertEqual(publish("queued"), "needs you")
        card_path, saved = config.card_path(SEAT), config.card_path(SEAT).read_text()
        card_path.write_text("{"), keep(d), self.assertEqual(publish(), "needs you")
        card_path.write_text(saved), self.assertEqual(notify._card_read(SEAT)["displayed"], {"ids": [c]})

    def test_stale_first(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        seat = {"name": SEAT, "attached": False}

        def first(qid, drawn, replied=False):
            """Reads, event and sent flag of a confirmed queue's first tick, its controls now `drawn`."""
            watch.seat_write(SEAT, unasked=None)
            self.looked("worked-on")
            watch.keep(SEAT, "Which shape?", question_id=qid)
            self.assertEqual(self.looked("counting")[0], "needs you")
            if replied:
                notify.answered(SEAT, self.now, replies=[qid])
            self.now += notify.CARD_WAIT + 1
            reads = []
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "pane_text", side_effect=lambda target: reads.append(target)
                                 or "\n".join(drawn) + "\n"):
                notify.transition(SEAT, now=self.now, seat=seat)
            return reads, self.card_event(), notify._card_read(SEAT)["sent"]

        launch = [{**seat, "pane": "%7"}]
        for replied in (False, True):
            gone = first(codex.question_id(f"gone_{replied}", 0), PANES["worked-on"], replied)
            self.assertEqual((gone, self.posts), (([] if replied else launch, None, False), []), replied)
        a = codex.question_id("drawn", 0)
        reads, event, sent = first(a, PANES["counting"])
        self.assertEqual((reads, event["question_ids"], sent, len(self.posts)), (launch, [a], True, 1))
        reads, event, sent = first(codex.question_id("blank", 0), ["\x1b[48;5;235m"])    # attributes alone
        self.assertEqual((reads, event, sent, len(self.posts)), (launch, None, False, 1))

    def test_unidentified_gone(self):
        self.status, seat = "delivered", {"name": SEAT, "attached": False, "pane": "%9"}
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        ids, launch = [codex.question_id("call_1", n) for n in range(2)], [{**seat, "pane": "%7"}]
        def start(*kept, launch="%7"):
            watch.seat_write(SEAT, unasked=None), self.looked("worked-on")
            [watch.keep(SEAT, f"Which {n}?", question_id=q) for n, q in enumerate(kept)]
            with patch.object(orch, "launch_pane", return_value=launch):
                self.assertEqual(self.looked("counting")[0], "needs you")
            return notify._card_read(SEAT)["since"]
        def poll(drawn, advance=notify.CARD_WAIT, *, launch="%7", wait=notify.CARD_WAIT):
            self.now += advance
            reads = []
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(orch, "launch_pane", return_value=launch), \
                    patch.object(watch, "pane_text", side_effect=lambda t: reads.append(t) or "\n".join(drawn) + "\n"):
                notify.transition(SEAT, now=self.now, seat=seat, wait=wait)
            return (reads, self.card_event(), notify._card_read(SEAT)["since"],
                    notify._card_read(SEAT)["sent"], len(self.posts))
        # Gone, blank, or unclassifiable final capture defers without restarting the clock; a later look sends once.
        since = start(*ids)
        for drawn, advance in ((PANES["worked-on"], notify.CARD_WAIT), ([""], 1), (["\x1b[48;5;235m"], 1)):
            self.assertEqual(poll(drawn, advance), (launch, None, since, False, 0))
        with patch.object(watch, "screen_state", side_effect=config.Error("bad manifest")):
            self.assertEqual(poll(PANES["counting"], 1), (launch, None, since, False, 0))
        with patch.object(orch, "launch_pane", return_value="%7"):
            self.assertEqual((self.looked("counting", advance=1)[0], len(self.posts), "question_ids" in self.card_event(),
                              self.looked("counting")[0], len(self.posts)), ("needs you", 1, False, "needs you", 1))
        # Missing hook or launch_pane verifies controls without binding ids, preferring the launch pane.
        for n, (kept, target) in enumerate((((), "%7"), ((), None), (ids[:1], None)), 2):
            since, expect = start(*kept, launch=target), launch if target else [seat]
            self.assertEqual(poll(PANES["worked-on"], launch=target), (expect, None, since, False, n - 1))
            reads, ev, _, sent, posts = poll(PANES["counting"], 1, launch=target)
            self.assertEqual((reads, "question_ids" in ev, sent, posts), (expect, False, True, n))
        # Explicit wait=0 skips recheck; unclassifiable final capture with bound ids still defers.
        start(*ids), self.assertEqual(poll(PANES["worked-on"], 0, wait=0)[4], 5)
        since = start(ids[0])
        with patch.object(watch, "screen_state", side_effect=config.Error("bad manifest")):
            self.assertEqual(poll(PANES["counting"]), (launch, None, since, False, 5))

    def test_delivery_redraw(self):
        self.status = "delivered"
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        seat = {"name": SEAT, "attached": False}

        def keep(*ids):
            watch.seat_write(SEAT, unasked=None)
            for n, qid in enumerate(ids):
                watch.keep(SEAT, f"Which option {n}?", question_id=qid)

        def start(*ids):
            self.looked("worked-on")
            keep(*ids)
            self.assertEqual(self.looked("counting" if len(ids) == 1 else "queued")[0], "needs you")

        def tick(drawn, advance=notify.CARD_WAIT, *, launch="%7"):
            self.now += advance
            capture = drawn if callable(drawn) else (lambda _t: "\n".join(drawn) + "\n")
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(orch, "launch_pane", return_value=launch), \
                    patch.object(watch, "pane_text", side_effect=capture):
                notify.transition(SEAT, now=self.now, seat=seat)

        def stale(posts):
            self.assertEqual((self.card_event(), notify._card_read(SEAT)["sent"], len(self.posts),
                              notify.terminal_notice.call_count), (None, False, posts, posts))

        def delivered(ids, posts):
            ev = self.card_event()
            self.assertEqual((ev["question_ids"], ev["status"], notify._card_read(SEAT)["sent"],
                              len(self.posts), notify.terminal_notice.call_count),
                             (ids, "delivered", True, posts, posts))

        a, a2, a3, a4, b, p1, p2 = (codex.question_id(f"call_{n}", 0) for n in range(7))
        # Blank/missing launch pane with A pending defers; returning A delivers once without a new
        # wait and does not repeat after a working look.
        start(a)
        for drawn, advance, launch in (([""], notify.CARD_WAIT, "%7"),
                                       (["\x1b[48;5;235m"], 1, "%7"), (PANES["counting"], 1, None)):
            tick(drawn, advance, launch=launch), stale(0)
        tick(PANES["counting"], 1), delivered([a], 1)
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(notify._card_read(SEAT)["delivered_question_ids"], [a])
        self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
        stale(1)
        # Blank without A pending, and A vanishing or replaced during capture (even on parser
        # error), defer without an event.
        start(a2), notify.answered(SEAT, self.now, replies=[a2]), tick(["\x1b[48;5;235m"]), stale(1)
        start(a3)
        tick(lambda _t: (watch.seat_write(SEAT, unasked=None), "\n".join(PANES["counting"]) + "\n")[1])
        stale(1)
        start(a3)
        with patch.object(watch, "screen_state", side_effect=config.Error("bad manifest")):
            tick(lambda _t: (keep(b), "\n".join(PANES["counting"]) + "\n")[1])
        stale(1)
        start(a3)
        classify = watch.screen_state
        with patch.object(watch, "screen_state", side_effect=lambda h, c: (keep(b), classify(h, c))[1]):
            tick(PANES["counting"])
        stale(1)
        # Unsent B replacing A at A's deadline with controls drawn defers, then gets a full minute
        # from the next writing look before one identified alert; partial overlap still delivers.
        start(a4), keep(b), tick(PANES["counting"]), stale(1)
        for advance in (1, notify.CARD_WAIT - 1):
            self.assertEqual(self.looked("counting", advance=advance)[0], "needs you")
            stale(1)
        self.assertEqual(self.looked("counting", advance=1)[0], "needs you")
        delivered([b], 2)
        start(p1, p2), keep(p2), tick(PANES["counting"]), delivered([p2], 3)

        # A skip during capture or a busy receipt leaves the single draw for the next poll.
        path = codex.prepare(SEAT, self.root, None)
        def skip(qid):
            with codex._locked_receipt(path) as receipt:
                receipt["skipped_questions"] = [qid]
            return "\n".join(PANES["counting"])

        start(a4, b, p1)
        tick(lambda _: skip(a4)), stale(3)
        self.assertNotIn("question_ids", self.mismatch_episode(4))
        keep(a, a2, a3)
        self.assertNotIn("question_ids", self.mismatch_episode(5))
        self.looked("worked-on"), self.looked("counting")
        tick(lambda _: skip(a)), stale(5)
        self.assertNotIn("question_ids", self.mismatch_episode(6))
        self.assertIsNone(self.mismatch_episode(6))
        with codex._locked_receipt(path) as receipt:
            tick(PANES["counting"]), stale(6)
            receipt["skipped_questions"] = [a, a2]
        tick(PANES["counting"])
        self.assertEqual(self.card_event()["question_ids"], [a3])       # the one left, drawn alone
        self.assertIsNone(self.mismatch_episode(7))
        self.assertIsNone(self.mismatch_episode(7, "queued"))
        path.write_text("{")
        keep(a, a2)
        for posts in (8, 9):   # an unreadable receipt could have missed a skip
            self.assertNotIn("question_ids", self.mismatch_episode(posts))

    def test_new_queue_between_polls(self):
        ids = [codex.question_id(f"call_{n}", 0) for n in range(9)]
        self.status = "delivered"
        launch = self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))

        def kept(*numbers):     # an answer read from history leaves no `answered_at`
            watch.seat_write(SEAT, unasked=None)
            for n in numbers:
                watch.keep(SEAT, "Which shape?", question_id=ids[n])

        def stop():             # its turn over, what it kept is the chat's notice
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                notify.ask_kept(SEAT)

        def look(posts, name="counting", **how):
            self.assertEqual(self.looked(name, **how)[0], "needs you")
            self.assertEqual(len(self.posts), posts)

        kept(0)
        look(0), look(1), look(1)
        self.assertEqual(launch.call_count, 3 + 1)  # each look's; the card's to deliver, not after

        kept(1)
        look(1)
        self.now -= 1
        look(1)                         # 59 seconds after the look that found it
        look(2), look(2), look(2)
        self.assertEqual(self.card_event()["question_ids"], [ids[1]])

        kept(2)                         # held while the owner is there, and a minute after
        look(2, attached=True), look(2, attached=True), look(2), look(3)

        kept(3, 4)
        look(3, "queued"), look(4, "queued")
        kept(4)                         # partly answered, then joined by another: no news
        look(4), look(4)
        kept(4, 5)
        look(4, "queued"), look(4, "queued")
        kept(5)                         # nothing delivered is left
        look(4, "queued"), look(4), look(5)     # once as many are drawn as kept

        stop()                          # in the chat's notice too, its card still a queue's
        kept(6)
        look(6, wait=0)                 # an explicit command waits for no minute

        notify.clear(SEAT)
        self.assertEqual(self.looked("worked-on")[0], "working")
        kept(7), stop()
        self.fact["event"] = "Stop"
        look(6, "idle", pane=COMPOSER), look(7, "idle", pane=COMPOSER)
        self.fact["event"] = "UserPromptSubmit"
        kept(8)                         # that card came from the chat, not from a queue
        look(7), look(7)

    def test_one_asked_right_after_a_skip_gets_an_alert_of_its_own(self):
        """A card the owner skipped holds back no later question's alert, though no look came
        between, and what they left open pages them once."""
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        path, ids = codex.prepare(SEAT, self.root, None), [codex.question_id("call", n) for n in range(6)]
        self.status, notify.terminal_notice.return_value = "disabled", True

        def look(skipped, asked, *alerts, name="counting", again=0):
            for n in range(len(notify._pending_question_ids(SEAT)), asked):
                watch.keep(SEAT, f"Which option {n}?", ids[n])
            with codex._locked_receipt(path) as receipt:
                receipt["skipped_questions"] = ids[:skipped]
            for posts in alerts:
                self.assertEqual((self.looked(name)[0], len(self.posts), notify.terminal_notice.call_count),
                                 ("needs you", posts, posts - again))

        self.status = look(0, 1, 0, 1) or "delivered"      # with no webhook the notice on the desktop is the alert
        look(1, 2, 1, 2)
        look(1, 3, 2, 2, name="queued")     # joins the one alerted
        look(2, 3, 2, 3)                    # until that one is skipped too
        self.looked("worked-on"), look(2, 3, 3, 3)      # drawn again, no news
        look(2, 4, 4), self.looked("worked-on"), look(3, 4, 4, 5)   # one was drawn, so the other is news
        self.status = "pending"
        look(4, 5, 5, 6), look(5, 6, 6, 7)      # the one before never went out
        self.assertEqual(self.card_event()["question_ids"], ids[5:])
        self.looked("worked-on"), look(5, 6, 7), look(5, 6, 8, again=1)     # tried anew, but told once here
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Which port?")      # in the chat, not on a card
        look(6, 6, 8, 9, name="worked-on", again=1)

    def test_each_question_skipped_in_turn_leaves_the_next_its_alert(self):
        """Every Ctrl+] of a turn goes on the receipt, not its first alone, also where several
        read alike; and the question left goes on needing the owner in a window too short to draw it."""
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        path, self.status = codex.prepare(SEAT, self.root, None), "delivered"
        ids = [codex.question_id(f"call_{n}", 0) for n in range(3)]
        ids += [*(codex.question_id("call_3", n) for n in range(2)), *(codex.question_id(f"call_{n}", 0) for n in (5, 6))]
        first = ["\x1b[2m  1 of 2\x1b[0m"], HINT + "   shift+← next question"
        short = patch.object(watch, "_pane_frame", return_value=(4, "\n".join(COMPOSER[:4])))
        line = lambda title: codex.question_line({"title": title, "options": ["Circle", "Square"]})

        def skip(title, place=(), hint=HINT):
            rows = [WORKING, QUEUED[0], *place, f"  \x1b[38;5;75m{title}\x1b[39m", "",
                    "  \x1b[1;7m› 1. Circle\x1b[0m", "    2. Square", "    3. Other", hint]
            self.looked("open", rows)
            codex.skip_observer(SEAT, lambda: "\n".join(rows) + "\n", path)()()
            return codex.read(config.session_record(SEAT))["skipped_questions"]

        for n, (qid, title) in enumerate(zip(ids, ("Which shape?", "Which shape?", "Which size?"))):
            watch.keep(SEAT, line(title), question_id=qid)
            self.looked("counting"), self.looked("counting")
            self.assertEqual((len(self.posts), self.card_event()["question_ids"]), (n + 1, [qid]))
            with short:
                self.assertEqual(self.looked("worked-on")[0], "needs you")
            self.looked("counting")
            self.assertEqual(skip(title), ids[:n + 1])
        watch.keep_questions(SEAT, [(line("Which shape?"), qid) for qid in ids[3:5]])
        self.assertEqual(skip("Which shape?", *first), ids[:4])
        self.looked("counting"), self.looked("counting")
        self.assertEqual(skip("Which shape?"), ids[:5])
        watch.keep(SEAT, line("Which port?"), question_id=ids[5])
        self.looked("counting"), self.looked("counting")
        watch.keep(SEAT, line("Which host?"), question_id=ids[6])
        self.assertEqual((skip("Which host?", ["\x1b[2m  2 of 2\x1b[0m"], PREV), len(self.posts)), ([*ids[:5], ids[6]], 5))
        self.looked("worked-on"), self.looked("counting"), self.looked("counting")
        self.assertEqual(len(self.posts), 5)      # the one left was told of already
        # one answered beside one skipped, its answer read only once the window is too short
        watch.seat_write(SEAT, unasked=None)
        ids = [codex.question_id("call_7", n) for n in range(3)]
        watch.keep_questions(SEAT, [(line(f"Which option {n}?"), qid) for n, qid in enumerate(ids)])
        three = [WORKING, QUEUED[0], "  ? 3 questions", QUEUED[2], *COMPOSER]
        self.looked("three", three), skip("Which option 0?", ["\x1b[2m  1 of 3\x1b[0m"], first[1])
        self.looked("queued"), self.looked("counting"), notify.answered(SEAT, self.now, replies=ids[1:2])
        with short:
            self.assertEqual(self.looked("worked-on")[0], "needs you")

    def test_case_sensitive_queue(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        first, second = (codex.question_id("call_1", n) for n in range(2))
        watch.keep(SEAT, "Use README.md?", question_id=first)
        watch.keep(SEAT, "Use readme.md?", question_id=second)
        self.status = "pending"
        self.looked("queued"), self.looked("queued")
        event = self.card_event()
        self.assertEqual(event["status"], "pending")
        self.assertEqual(event["question_ids"], [first, second])

        notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[second])
        self.assertEqual(notify._pending_question_ids(SEAT), [first])
        self.assertEqual(self.looked("counting")[0], "needs you")
        self.status = "delivered"
        self.now += 100000
        notify.retry_pending(log=lambda _: None)
        self.assertEqual(notify._read_event(event["id"])["status"], "delivered")

    def test_one_asked_right_after_a_typed_message_gets_an_alert_of_its_own(self):
        """A message the owner types into the turn puts away every card on the screen, so none of
        them holds back a later question's alert, though no look came between.  One that replies to
        a card answers that card alone: the others stand, with the alert they had."""
        said, ids = [], [codex.question_id("call", n) for n in range(4)]
        for of, name, how in ((orch, "launch_pane", {"return_value": "%7"}),
                              (notify.time, "time", {"side_effect": lambda: self.now}),
                              (notify, "conversation_of", {
                                  "return_value": (orch.harness_plugin("codex"), {}, "", "acme")}),
                              (notify, "owner_messages", {"side_effect": lambda *_a, **_kw: said})):
            self.stack.enter_context(patch.object(of, name, **how))
        self.status = "delivered"

        def ask(*numbers):
            watch.keep_questions(SEAT, [(f"Which option {n}?", ids[n]) for n in numbers])

        def types(**reply):
            self.now += 1
            said.append({"at": self.now, "text": "words", **reply})
            self.now += 1

        def look(posts, name="counting"):
            notify.answer_typed(log=str)
            self.assertEqual((self.looked(name)[0], len(self.posts)), ("needs you", posts))

        ask(0, 1), look(0, "queued"), look(1, "queued")
        types(replies=ids[:1]), look(1), look(1)
        self.status = "disabled"      # no webhook: the notice on the desktop is the alert
        types(), ask(2), look(1), look(2)
        types(), ask(3), look(2), look(3)
        types()
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Which option 3?")      # the same again, in the chat and not on a card
        self.now += 1
        look(3, "worked-on"), look(4, "worked-on")
        self.status = "delivered"
        types(), ask(0), look(4), look(5)
        for again in "ab":      # left open and asked again at once, in the same words: they were told of it
            types(), watch.keep_questions(SEAT, [("Which option 0?", codex.question_id(again, 0))])
            look(5), look(5), look(5)
        ask(1), look(5, "queued"), look(5, "queued")        # one that joins it waits until it is over, as ever
        types(replies=[codex.question_id("b", 0)]), look(5), look(6)

        def both(call):         # one on a card, and one by command, which reads what was typed before it (`notify.shaped`)
            watch.keep_questions(SEAT, [("Which port?", codex.question_id(call, 0))])
            notify.answer_written(SEAT)
            with notify.session_lock(SEAT):
                notify._said(SEAT, "needs", "Which host?")
        types(), both("c"), look(6), look(7)
        types(), both("d"), look(7), look(7)
        types(), both("e"), notify.main(["settled"]), both("f"), look(7), look(8)       # taken back, they are news

        def ends():
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                self.assertTrue(notify.ask_kept(SEAT))
        for call, early in (("g", False), ("h", True)):      # that message read after its turn's end, or before it
            types(), watch.keep_questions(SEAT, [("Which port?", codex.question_id(call, 0))])
            if early:
                notify.answer_typed(log=str)
            self.now += 70      # asked again at once, though a look finds it only once its turn's end has asked it in the chat
            ends()
            look(8, "worked-on"), look(8, "worked-on")

        def pair(call):
            watch.keep_questions(SEAT, [(f"Which {it}?", codex.question_id(call, n)) for n, it in enumerate(("port", "host"))])
        types(), pair("i"), look(8, "queued"), look(9, "queued")
        for posts, over in ((9, lambda: types(replies=[codex.question_id("i", 0)])),
                            (10, lambda: notify.main(["settled", "Which port?"]))):
            over()      # answered or taken back, and asked anew beside the one alerted: nobody was told of it
            watch.keep_questions(SEAT, [("Which port?", codex.question_id(f"j{posts}", 0))]), look(posts, "queued")
            types(), pair(f"k{posts}"), look(posts, "queued"), look(posts + 1, "queued")
        types(), notify.answer_typed(log=str)
        self.now += 70
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Which port?")      # not at once, and in the chat, before a tick ended the card's alert
        look(11, "worked-on"), look(12, "worked-on")

        def port(call):
            watch.keep_questions(SEAT, [("Which port?", codex.question_id(call, 0))])
        types(), port("l"), look(12), look(12)
        types(), self.looked("worked-on", advance=5), port("m"), look(12), look(12)     # off the screen before that message is read
        types(), notify.answer_typed(log=str)
        self.now += 70
        port("n"), types(), port("o"), look(12), look(13)       # the one before it was not at once, and no alert told of it
        watch.seat_write(SEAT, unasked=None)
        types(), pair("p"), look(13, "queued"), look(14, "queued")
        watch.seat_write(SEAT, unasked=watch._kept(watch.questions_kept(watch.seat_read(SEAT)["unasked"])[1:]))
        look(14), port("q"), look(14, "queued")     # gone without a word, and asked anew beside the other
        types(), pair("r"), look(14, "queued"), look(15, "queued")
        types(), port("s"), self.looked("worked-on", advance=1)     # both on record, and off the screen, before that message is read
        notify.answer_typed(log=str), watch.keep_questions(SEAT, [("Which host?", codex.question_id("t", 0))])
        self.looked("queued", advance=1), self.looked("worked-on", advance=1), ends(), look(15, "worked-on"), look(15, "worked-on")
        types(), notify.answer_typed(log=str)
        watch.seat_write(SEAT, unasked=watch._kept([{"text": "Which port?", "id": codex.question_id("u", 0)}]))
        ends(), look(16, "worked-on"), look(16, "worked-on")        # nobody can say when it was asked
        config._write_json(config.notify_path(SEAT), {k: v for k, v in notify.last(SEAT).items() if k not in (
            "asked_at", "question_times", "card_times")})
        types(), port("v"), look(16), look(17)      # nor when that one was, which the message put away
        types(), port("w"), look(17, "queued"), look(18, "queued")      # the screen draws one more, which is on no record
        write = notify._card_write

        def full(name, card):
            if card.get("sent"):
                raise OSError("disk")
            write(name, card)
        types(), notify.answer_typed(log=str), self.looked("worked-on"), ask(0), look(18)
        with patch.object(notify, "_card_write", side_effect=full):
            look(18)
        notify.retry_pending(log=str)       # delivered, though its card never said it was sent
        types(), ask(0), look(19), look(19)
        types(), notify.answer_typed(log=str)
        self.status = "pending"
        pair("x"), look(19, "queued"), look(20, "queued"), types(replies=[codex.question_id("x", 0)]), notify.answer_typed(log=str)
        self.status, self.now = "delivered", self.now + 100000
        notify.retry_pending(log=str)       # delivered only after one of them was answered: it tells of the other alone
        port("y"), types(), pair("z"), look(21, "queued"), look(22, "queued")
        with patch("agentkit.questions.unskipped", return_value=[]), notify.session_lock(SEAT):
            watch.turn_ended(SEAT), self.assertFalse(notify.ask_kept(SEAT))
        self.now += 1
        port("1"), types(), port("2"), look(22), look(23)       # skipped, and asked anew

        def chat():
            with notify.session_lock(SEAT):
                notify._said(SEAT, "needs", "Which port?")
        for call, joins in (("3", lambda: port("4")), ("5", lambda: None)):     # in the chat too, minutes later and dated anew
            self.now += 300
            chat(), joins(), types(), port(call), look(23), look(23)        # one message puts away each record of it
        for over in (lambda: (types(), notify.answer_typed(log=str)), lambda: notify.main(["settled"])):
            with patch.object(notify, "_card_write", wraps=write, side_effect=[OSError("disk"), *[DEFAULT] * 9]):
                over()      # put away, though its card could not say so
            self.assertFalse(watch.seat_read(SEAT).get("unasked"))
            self.now += 90
            port(f"6{len(self.posts)}"), look(len(self.posts)), look(len(self.posts) + 1)
        self.looked("worked-on")
        self.now += 300
        chat(), look(25, "worked-on"), look(26, "worked-on")        # no message put it away: it alerts as ever
        types(), pair("7"), look(26, "queued"), look(27, "queued"), types(replies=[codex.question_id("7", 1)])
        notify.answer_typed(log=str), self.looked("worked-on")
        self.now += 300
        chat(), look(27, "worked-on"), look(27, "worked-on")     # one did, and the alert beside it changes nothing
        types(), notify.answer_typed(log=str)
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Which host?")
        notify.transition(SEAT, wait=0)     # asked from outside, it goes out at once, within that minute
        self.assertEqual(len(self.posts), 28)
        port("8"), types(), port("9"), look(28), look(28)
        self.assertLessEqual(set(notify._card_read(SEAT)["told"]), {"Which port?", "Which host?"})     # none of long ago
        posts = 28
        for n, (reply, gap, stop, alerts) in enumerate((
                (False, 1, False, 0), (False, 1, True, 0), (False, 70, False, 1), (False, 70, True, 1), (True, 70, True, 1))):
            types(), port(f"a{n}"), look(posts), look(posts)
            types(**({"replies": [codex.question_id(f"a{n}", 0)]} if reply else {}))      # read only once it is asked again
            if not reply:
                self.looked("worked-on", advance=1)
            self.now += gap
            chat() if not stop else (port(f"b{n}"), ends())
            look(posts, "worked-on"), look(posts + alerts, "worked-on")     # by when it was asked again, not by when it was first
            posts += alerts
        types(), port("10"), notify.answer_typed(log=str)
        with patch.object(notify, "_card_write", wraps=write, side_effect=[OSError("disk"), *[DEFAULT] * 9]):
            self.assertEqual(notify.main(["settled"]), 0)
        self.now += 1
        port("11"), look(posts), look(posts + 1)        # taken back within that minute, though its card could not say so
        types(), port("12"), types(replies=[codex.question_id("12", 0)]), notify.answer_typed(log=str)
        port("12"), look(posts + 1), look(posts + 2)        # or answered: news, on a card of an id used before
        types(replies=[codex.question_id("other", 0)]), ends()
        self.now += 300
        chat(), look(posts + 2, "worked-on")        # no answer since was its own
        types(), port("13"), look(posts + 2), look(posts + 2)
        self.now += 300
        types(), port("14"), port("15"), look(posts + 2, "queued"), look(posts + 3, "queued")
        types(replies=[codex.question_id("14", 0)]), look(posts + 3)        # the other of its words stands, told of
        types(), port("16"), look(posts + 3), look(posts + 3)
        watch.keep_questions(SEAT, [("Which port?", 7), ("Which host?", None)])      # an id nobody can read
        types(), notify.answer_typed(log=str)

    def test_a_message_typed_past_a_card_lets_go_of_the_stall_its_owner_was_told_of(self):
        """The latch and its alert go, so ak types past the seat's next error."""
        said, qid = [], codex.question_id("call", 0)
        for of, name, how in ((notify.time, "time", {"side_effect": lambda: self.now}),
                              (notify, "conversation_of", {
                                  "return_value": (orch.harness_plugin("codex"), {}, "", "acme")}),
                              (notify, "owner_messages", {"side_effect": lambda *_a, **_kw: said})):
            self.stack.enter_context(patch.object(of, name, **how))
        with watch.state_lock():
            state = watch.load_state()
            state["stalls"][SEAT] = {"signature": "at capacity", "since": self.now, "told": self.now}
            watch._write_state(state)
        notify.record(SEAT, "needs", "fix-api is stalled", watcher=True)
        watch.keep_questions(SEAT, [("Which option?", qid)])
        notify.answer_typed(log=str)
        self.assertIn(SEAT, watch.load_state()["stalls"])      # nothing typed yet
        self.now += 1
        said.append({"at": self.now, "text": "words"})
        self.now += 1
        notify.answer_typed(log=str)
        self.assertNotIn(SEAT, watch.load_state()["stalls"])
        self.assertIsNone(notify.last(SEAT))

    def test_case_sensitive_stop(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        for mod in (notify, watch):
            self.stack.enter_context(patch.object(mod.time, "time", side_effect=lambda: self.now))
        def flush():
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                notify.ask_kept(SEAT)
        def said(q, at=None):
            with notify.session_lock(SEAT):
                notify._said(SEAT, "needs", q, at=self.now if at is None else at)
        state = lambda: (notify.questions(notify.last(SEAT)), notify.notice_question_ids(notify.last(SEAT)))

        # Distinct native titles survive Stop; a delayed reply to the newer one lets the earlier retry.
        first, second = (codex.question_id("call_1", n) for n in range(2))
        watch.keep(SEAT, "Use README.md?", question_id=first), watch.keep(SEAT, "Use readme.md?", question_id=second)
        self.status = "pending"
        self.looked("queued"), self.looked("queued")
        event = self.card_event()
        self.assertEqual((event["status"], event["question_ids"]), ("pending", [first, second]))
        flush()
        self.assertEqual(state(), (["Use README.md?", "Use readme.md?"], [first, second]))
        notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[second])
        self.assertEqual(state(), (["Use README.md?"], [first]))
        self.status, self.now = "delivered", self.now + 100000
        notify.retry_pending(log=lambda _: None)
        self.assertEqual(notify._read_event(event["id"])["status"], "delivered")

        # Distinct option case survives Stop; an exact whitespace copy keeps the latest native id.
        notify.clear(SEAT)
        opt_a, opt_b, opt_c = (codex.question_id("call_2", n) for n in range(3))
        text = codex.question_line({"title": "Which file?", "options": ["readme.md", "Other"]})
        upper = text.replace("readme.md", "README.md")
        for q, qid in ((upper, opt_a), (text.replace(" · ", " ·\n"), opt_b), (text, opt_c)):
            watch.keep(SEAT, q, question_id=qid)
        flush()
        self.assertEqual(state()[1], [opt_a, opt_c])
        notify.answered(SEAT, self.now + 1, replies=[opt_c])
        self.assertEqual(state(), ([upper], [opt_a]))

        # Plain vs native distinct case stays separate (even when standing plain gets an id in the
        # same batch); exact repeats keep the native id across plain publishes, and mixed batches
        # count only new questions.
        notify.clear(SEAT)
        asked_before = len(history.owner(0, self.now + 1000))
        low_id, up_id, extra_id = (codex.question_id("call_3", n) for n in range(3))
        said("Use README.md?")
        self.now += 5
        watch.keep(SEAT, "use readme.md?", question_id=low_id), watch.keep(SEAT, "Use  README.md?", question_id=up_id)
        self.now += 5
        said("Use README.md?"), watch.keep(SEAT, "Which port?", question_id=extra_id)
        self.now += 5
        flush()
        self.assertEqual(state(), (["Use README.md?", "use readme.md?", "Which port?"], [up_id, low_id, extra_id]))
        self.assertEqual(len(history.owner(0, self.now + 1000)) - asked_before, 3)
        said("Use   README.md?", self.now + 1)
        self.assertEqual(state()[1], [up_id, low_id, extra_id])
        notify.answered(SEAT, self.now + 2, typed=self.now - 8, replies=[up_id])
        self.assertEqual(state()[1], [low_id, extra_id])

        # Plain repeat between a newer native card and Stop still lets the newer card win and retry.
        notify.clear(SEAT)
        watch.keep(SEAT, "Use README.md?", question_id=low_id)
        flush()
        self.now += 2
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        said("Use README.md?", self.now + 1)
        self.now += 2
        flush()
        self.assertEqual(state(), (["Use README.md?"], [up_id]))
        self.assertTrue(notify._queue_asked(SEAT, {"status": "pending", "question_rule": notify.QUEUED_RULE,
                                                   "question_ids": [up_id]}))

        # Plain variant kept before standing plain gets a native id in the same Stop stays separate.
        notify.clear(SEAT)
        said("Use README.md?")
        self.now += 1
        watch.keep(SEAT, "Use readme.md?")
        self.now += 1
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        flush()
        self.assertEqual(state(), (["Use README.md?", "Use readme.md?"], [up_id]))
        notify.answered(SEAT, self.now + 2, typed=self.now + 1, replies=[up_id])
        self.assertEqual(state(), (["Use readme.md?"], []))

        # Pre-Stop reply before an intervening plain publish and trailing plain after exact native
        # copies clear cleanly with one wait from first ask; reopen plain repeats survive both Stop
        # and replies to another card.
        notify.clear(SEAT)
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        said("Use README.md?", self.now + 2)
        watch.turn_ended(SEAT)
        self.assertTrue(notify.answered(SEAT, self.now + 4, typed=self.now + 1, replies=[up_id]))
        self.assertIsNone(notify.last(SEAT))
        self.now += 10
        t0 = self.now
        watch.keep(SEAT, "Use README.md?", question_id=low_id)
        self.now += 1
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        self.now += 1
        watch.keep(SEAT, "Use README.md?")
        self.assertTrue(notify.answered(SEAT, t0 + 4, typed=t0 + 3, replies=[up_id]))
        flush()
        self.assertIsNone(notify.last(SEAT))
        self.assertEqual(history.owner(t0, t0 + 5), [(t0, "asked", None), (t0 + 3, "answered", 3)])
        self.now = t0 + 10
        t1 = self.now
        said("Use README.md?", t1)
        self.now = t1 + 1
        watch.keep(SEAT, "Use README.md?", question_id=low_id)
        self.now = t1 + 2
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        self.now = t1 + 3
        watch.keep(SEAT, "Use README.md?")
        self.now = t1 + 4
        watch.keep(SEAT, "Which port?", question_id=extra_id)
        self.assertTrue(notify.answered(SEAT, t1 + 6, typed=t1 + 5, replies=[up_id, extra_id]))
        self.assertEqual(tuple(sum(r[1] == k for r in history.owner(t1, t1 + 8)) for k in ("asked", "answered")), (2, 2))
        self.now = t1 + 10
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        self.now += 1
        watch.asking_again(SEAT, watch.ASKED_LINE)
        said("Use README.md?", self.now + 1)
        self.now += 2
        watch.keep(SEAT, "Which port?", question_id=extra_id)
        self.assertTrue(notify.answered(SEAT, self.now + 2, typed=self.now + 1, replies=[extra_id]))
        self.assertEqual(state()[0], ["Use README.md?"])
        notify.clear(SEAT)
        watch.keep(SEAT, "Use README.md?", question_id=up_id)
        flush()
        self.now += 5
        watch.asking_again(SEAT, watch.ASKED_LINE)
        said("Use README.md?", self.now + 1)
        self.now += 2
        watch.keep(SEAT, "Which port?")
        flush()
        self.assertEqual(state()[0], ["Use README.md?", "Which port?"])

        # Legacy folded records normalize on read (including raw reads); exact keys win first.
        for body, expected in (
            ({"text": "Use README.md?", "asked_at": {"use readme.md?": self.now},
              "question_ids": {"use readme.md?": up_id}}, {"Use README.md?": up_id}),
            ({"text": "Use README.md? Also: use readme.md?", "questions": ["Use README.md?", "use readme.md?"],
              "asked_at": {"Use README.md?": self.now, "use readme.md?": self.now + 1},
              "question_ids": {"use readme.md?": low_id}}, {"use readme.md?": low_id}),
        ):
            raw = {"session": SEAT, "kind": "needs", "time": self.now, **body}
            config.notify_path(SEAT).write_text(json.dumps(raw) + "\n")
            self.assertEqual(notify.last(SEAT)["question_ids"], expected)
            self.assertTrue(notify._queue_asked(SEAT, {"status": "pending", "question_rule": notify.QUEUED_RULE,
                                                       "question_ids": list(expected.values())}))

    def test_case_sensitive_options(self):
        first, copy, latest = (codex.question_id("call_1", n) for n in range(3))
        text = codex.question_line({"title": "Which file?", "options": ["readme.md", "Other"]})
        watch.keep(SEAT, text.replace("readme.md", "README.md"), question_id=first)
        watch.keep(SEAT, text.replace(" · ", " ·\n"), question_id=copy)
        watch.keep(SEAT, text, question_id=latest)
        notify.answered(SEAT, self.now + 1, replies=[latest])
        self.assertEqual(notify._pending_question_ids(SEAT), [first])

    def test_one_taken_back_with_its_card_open_asks_no_more(self):
        self.test_questions_taken_back_are_put_away_with_their_owners_own_keys(opened=True)

    def test_questions_taken_back_are_put_away_with_their_owners_own_keys(self, opened=False):
        """Each row: the cards drawn (`>` the next one is open, `_` at its text field or opens there, `=` in one without choices,
        `~` with words in it, `!` with no room for its hints, `^` its owner left the queue at that one), the questions on record (`B` skipped,
        `x` has no card), the one taken back or all, the rows drawn above, what happens, mostly once the pane is read, and the cards left."""
        drawing, played, told, pending = self.root / "drawing.json", self.root / "queue.py", [0], watch.questions.pending
        played.write_text(QUEUE)

        def says(*keys):        # the card open and those left, once those keys are through
            if keys:
                told[0] += 1
                TMUX_OUT("send-keys", "-t", pane, *keys)
            for _ in range(3000):
                title = TMUX_OUT("display-message", "-p", "-t", pane, "#{pane_title}")[1].split(" ")
                if title[0] == str(told[0]):
                    return int(title[1]), " ".join(title[2:]).strip()
                time.sleep(.01)
            self.fail("its pane stands still")

        def ask(*titles):
            for at, title in enumerate(titles):
                qid = codex.question_id(f"call-{title}-{at}", 0) if title != "x" else None
                watch.keep(SEAT, f"Which {title}?", question_id=qid)
        self.addCleanup(TMUX_OUT, "kill-server")
        rc, pane = TMUX_OUT("-f", "/dev/null", "new-session", "-dP", "-F", "#{pane_id}", "-s", SEAT, "-x", "100", "-y", "40",
                            shlex.join([sys.executable, str(played), str(drawing)]))
        self.assertEqual(rc, 0, pane)
        TMUX_OUT("new-window", "-t", SEAT, "cat")       # which its owner looks at instead
        says()
        aside, quoted = [" Aside ×                 +  ›"], ["• Press ^] skip, or shift+← edit:", *QUEUED[1:]]
        types = lambda: (drawing.write_text(drawing.read_text().replace("Other", "Teal").replace(", 0, 0]", ", [99, 9], 0]")), says("r"))
        opens, skips = lambda: says("S-Left", "."), lambda: says("S-Left", "C-]", "C-]", ".")
        asks = lambda: watch.keep(SEAT, "Which c?", question_id=codex.question_id("call-a-0", 0))       # under an id of theirs
        comes = lambda: (drawing.write_text(drawing.read_text().replace('"b"]', '"b", "c"]')), says("r"))
        unread, unsure = (lambda value=each: row.enter_context(patch.object(watch, "pane_unread", return_value=value))
                          for each in (True, None))
        torn = lambda: config.seat_state_path(SEAT).write_text("{")
        shared = lambda: TMUX_OUT("set-option", "-w", "-t", pane, "synchronize-panes", "on")
        for drawn, kept, taken, over, then, left in (
                ("a b", "a b", "", [], None, ""), ("a ^b", "a b", "", [], None, ""), ("a b", "a b c", "", [], None, ""),
                ("a b", "a b c", "", [], comes, ""), ("a", "a B", "", quoted, None, ""),
                ("a b c", "a b c", "a", [], None, "b c"), ("a b c", "a b c", "b", [], None, "a c"), ("a b c", "a b c", "c", [], None, "a b"),
                ("a ^b c", "a b c", "a", [], None, "b c"), ("a b ^c", "a b c", "b", [], None, "a c"), ("^a b c", "a b c", "c", [], None, "a b"),
                ("a b a", "a b a", "a", [], None, "b"), ("a c", "a B c", "a", [], None, "c"),
                ("a", "a a x", "a", [], None, "a"), ("a a", "a a x", "a", [], None, ""),
                # an open one goes where all go, but not one they have typed in
                ("> a", "a", "", quoted, None, ""), ("a > b", "a b c", "", [], None, ""), (">_ a b", "a b", "", [], None, ""), (">= a b", "a b", "", [], None, ""),
                (">~ a b", "a b", "", ["  Type your answer"], None, "> a b"), ("> a b", "a b", "", [], types, "> a b"), ("> a b", "a b", "a", [], None, "> a b"),
                ("> a b", "a B", "", [], None, "> a b"), ("> a b", "a b", "", [], shared, "> a b"), ("> a b", "a b", "", aside, None, "> a b"),
                ("> a b", "a b", "", [], lambda: says("Escape", "."), "a b"),
                # more than its record asks; fewer, and one stays; no queue to be seen; none
                ("a b", "a B", "", [], None, "a b"), ("a b", "a b c", "b", [], None, "a b"), ("a b", "a b", "", [], "hidden", "a b"),
                ("", "a", "", quoted, None, ""), ("a b", "a b", "", quoted, opens, "> a b"), ("_ a b", "a b", "", quoted, opens, "> a b"),
                ("! a b", "a b", "", quoted, opens, "> a b"), ("a b", "a b", "b", quoted, opens, "> a b"), ("a b", "a b", "", quoted, skips, ""),
                ("a b", "a b", "", [], "asked c", "a b"), ("a b c", "a b", "", [], "asked c", "a b c"),
                ("a b", "a b", "a", [], "asked c", "a b"), ("a b", "a b", "a", [], "asked a", "b"),
                ("a b", "a b", "", [], asks, "a b"), ("a b", "a b", "b", [], asks, "a b"),
                ("a b", "a b", "", [], torn, "a b"), ("a b", "a b", "a", [], torn, "a b"),
                ("a b", "a b", "", [], unread, "a b"), ("a b", "a b", "", [], unsure, "a b"), ("a b", "a b", "", aside, None, "a b"),
                ("a b", "a b", "", [], shared, "a b"), ("a b", "a b", "", [], "refused", "a b"), ("a b", "a b", "", [], "unnamed", "a b")):
            if (">" in drawn) != opened:
                continue
            happens, unnamed = [then] if callable(then) else [], then == "unnamed"

            def asked(*args):       # one more, just as it reads what to take back
                if str(then).startswith("asked"):
                    watch.keep(SEAT, f"Which {then[-1]}?", question_id=codex.question_id("call-d-0", 0))
                return pending(*args)

            def server(*args, **how):
                if args[0] == "if-shell":
                    with watch.seat_lock(SEAT, wait=False) as free:     # none can be asked there
                        self.assertFalse(free)
                    if then == "refused":
                        raise OSError("no tmux")
                answer = TMUX_OUT(*args, **how)
                if "capture-pane" in args and happens:
                    happens.pop()()
                return answer

            TMUX_OUT("set-option", "-w", "-t", pane, "synchronize-panes", "off")
            TMUX_OUT("set-option", *["-u"] * unnamed, "-t", SEAT, orch.PANE_OPTION, *[pane] * (not unnamed))
            if unnamed:     # not known for its launch's, though they look at it
                TMUX_OUT("select-window", "-t", pane)
            shut = "worked-on" if then == "hidden" else "recounting" if "c" in kept else "queued"
            cards, before = re.findall("[a-z]", drawn), len(re.findall("[a-z]", drawn.partition(">")[0]))
            field = "  Type your answer" if "=" in drawn else OPEN[-1].replace("Other", "Teal" if "~" in drawn else "Other")
            card = [*[f"  {before + 1} of {len(cards)}"] * (len(cards) > 1), *OPEN[1:-1], field, PREV if before else HINT,
                    *["  shift+← next question"] * (before + 1 < len(cards))]
            at = [len(over) + 2 + card.index(field), len(field) + 1 if "~" in drawn else re.search("[TO]", field).start() + 1]
            drawing.write_text(json.dumps([[*over, WORKING], PANES[shut][1:], card * ("!" not in drawn), cards, before + 1 if opened else 0, at if set("_=~") & set(drawn) else 0,
                                           len(re.findall("[a-z]", drawn.partition("^")[0])) + 1 if "^" in drawn else 0]))
            with self.subTest(drawn=drawn, kept=kept, taken=taken, over=over, left=left), ExitStack() as row, \
                    patch.object(orch, "tmux_out", server), patch.object(watch.questions, "pending", asked), \
                    patch.object(watch.questions, "dismissed", lambda _name, kept: {q["id"] for q in kept if "Which B?" in q["text"]}):
                says("r"), ask(*kept.split()), notify.main(["settled", *["Which", f"{taken}?"] * bool(taken)])
                self.assertEqual((says("."), happens), ((left.count(">"), left.strip("> ")), []))
                stays = [each for each in kept.split() if taken and each not in (taken, "B")] * (then is not torn)
                stays += ["c"] * (then is asks or bool(taken) and then == "asked c")
                self.assertEqual(pending(SEAT), [f"Which {each}?" for each in stays])
            notify.clear(SEAT)
        with patch.object(orch, "tmux_out", TMUX_OUT):      # a terminal that cannot be asked is not one without keys
            self.assertEqual([watch.pane_unread({"name": SEAT, "pane": each}) for each in (pane, "%99")], [False, None])
            with patch.object(os, "open", side_effect=OSError):
                self.assertIsNone(watch.pane_unread({"name": SEAT, "pane": pane}))
            TMUX_OUT("set-option", "-p", "-t", pane, orch.INPUT_TTY_OPTION, str(drawing))
            self.assertIsNone(watch.pane_unread({"name": SEAT, "pane": pane}))
        # its card gone, the seat works on, and the next one gets an alert of its own
        self.status = "delivered"
        ask("size"), self.looked("counting"), self.looked("counting"), notify.settled()
        self.assertEqual((self.looked("worked-on")[0], len(self.posts)), ("working", 1))
        ask("color")
        self.assertEqual(([self.looked("counting")[0] for _ in "ab"][-1], len(self.posts)), ("needs you", 2))

    def test_skip_retry(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))

        def queue(call, count=1, status="pending"):
            notify.clear(SEAT)
            self.looked("worked-on")
            ids = [codex.question_id(call, n) for n in range(count)]
            for title, qid in zip(("Which shape?", "Which size?"), ids):
                watch.keep(SEAT, title, question_id=qid)
            self.status = status
            pane = "counting" if count == 1 else "queued"
            self.looked(pane), self.looked(pane)
            event = self.card_event()
            self.assertEqual((event["status"], event["question_ids"]), (status, ids))
            self.status, self.now = "delivered", event["next_attempt"] or self.now
            return ids

        def retry(sent):
            before = len(self.posts)
            notify.retry_pending(log=lambda _: None)
            self.assertEqual(len(self.posts), before + sent)

        queue("ordinary")
        retry(1)

        ids = queue("single")
        token = "a" * 32
        config.update_session(SEAT, codex_launch=token)
        path = codex.path_for(config.session_record(SEAT))
        receipt = {"launch": token, "skipped_questions": ids}
        config._write_json(path, receipt)
        pending = self.card_event()
        retry(0)
        self.assertEqual(self.card_event(), pending)
        self.assertEqual(config._read_json(path), receipt)
        watch.turn_ended(SEAT)
        with notify.session_lock(SEAT):
            self.assertFalse(notify.ask_kept(SEAT))      # its Stop asks nothing skipped
        self.assertEqual((notify.last(SEAT), watch.seat_read(SEAT).get("unasked")), (None, None))
        retry(0)

        pair = queue("partial", 2)
        config._write_json(path, {"launch": token, "skipped_questions": ids + pair[:1]})
        with codex._locked_receipt(path):
            retry(0)
        retry(1)

        both = queue("both", 2, "blocked")
        config._write_json(path, {"launch": token, "skipped_questions": both})
        with patch.dict(os.environ, {notify.SINK_ENV: "http://127.0.0.1/fixed"}):
            retry(0)
            config.update_session(SEAT, codex_launch="b" * 32)
            retry(1)

        with patch.object(notify.secrets, "token_hex", return_value="a" * 32):
            queue("unreadable")
        path = codex.path_for(config.session_record(SEAT))
        path.write_bytes(b"\xff")
        pending, before = self.card_event(), len(self.posts)
        with patch.dict(os.environ, {config.SESSION_ENV: ""}):
            self.assertEqual(notify.main(["needs", "Which port?", "--session", SEAT]), 0)
        self.assertEqual(notify.last(SEAT)["text"], "Which port?")
        self.assertEqual((self.card_event(), len(self.posts)), (pending, before))
        retry(0)

        self.assertLess(pending["id"], notify._page_id("build"))
        self.status = "pending"
        notify.page("build", "Check build", "Build is waiting", happened=True)
        self.status, self.now = "delivered", self.now + 100000
        path.write_bytes(b"[" * 10000)
        retry(1)
        self.assertTrue(notify.paged("build"))
        self.assertEqual(self.card_event()["status"], "pending")
        path.write_bytes(b"[]")
        retry(1)

    def test_late_promotion(self):
        found = {"state": "at_prompt", "rule": "composer"}
        old, new, later = (codex.question_id(call, 0) for call in ("finished", "running", "later"))
        token = "a" * 32
        config.update_session(SEAT, codex_launch=token)
        config._write_json(codex.path_for(config.session_record(SEAT)),
                           {"launch": token, "skipped_questions": [old]})
        mark = watch.turn_ended

        def kept():
            return [(q["id"], "ended" in q)
                    for q in watch.questions_kept(watch.seat_read(SEAT).get("unasked"))]

        def mark_then_read(name):
            mark(name)
            self.assertTrue(watch.keep(name, "Which shape?", question_id=new))
            notify.answer_written(name)
            self.assertEqual(kept(), [(new, False)])

        # Another reader consumes the skipped prefix. Only the id distinguishes the next turn.
        self.assertTrue(watch.keep(SEAT, "Which shape?", question_id=old))
        with patch.object(watch, "turn_ended", side_effect=mark_then_read):
            watch.ask_kept_back(SEAT, "codex", found)
        self.assertIsNone(notify.last(SEAT))
        self.assertEqual(kept(), [(new, False)])

        def failed_mark(name):
            with patch.object(watch, "_seat_put", side_effect=OSError):
                mark(name)
            self.assertTrue(watch.keep(name, "Which size?", question_id=later))

        # A typer must still ask what it saw before typing, even if the marker write failed.
        with notify.session_lock(SEAT), patch.object(watch, "turn_ended", side_effect=failed_mark):
            watch.ask_kept_back(SEAT, "codex", found, held=True)
        self.assertEqual(notify.notice_question_ids(notify.last(SEAT)), [new])
        self.assertEqual(kept(), [(later, False)])

        watch.ask_kept_back(SEAT, "codex", found)
        self.assertEqual(notify.notice_question_ids(notify.last(SEAT)), [new, later])
        self.assertEqual(kept(), [])

    def test_superseded_stop(self):
        live_state, seat, pane = watch.live_state, {"name": SEAT, "attached": False}, "\n".join(BARE)
        kept = lambda: [(q["id"], "ended" in q)
                        for q in watch.questions_kept(watch.seat_read(SEAT).get("unasked"))]
        state = lambda: (notify.notice_question_ids(notify.last(SEAT)) if notify.last(SEAT) else None, kept())

        def look(event, at, qid, next_at=None):
            self.fact.update(event=event, at=at)
            def after_live(*args, **kwargs):
                observed = live_state(*args, **kwargs)
                self.assertEqual(observed["state"], "at_prompt")
                self.fact.update(event="UserPromptSubmit", at=next_at)
                self.assertTrue(watch.keep(SEAT, "Which size?", question_id=qid))
                return observed
            if next_at is None:
                self.assertTrue(watch.keep(SEAT, "Which port?", question_id=qid))
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "live_state", side_effect=after_live if next_at is not None else live_state):
                watch.look_at(seat, cfg=self.cfg, pane=pane)

        ids = [codex.question_id(n, 0) for n in ("call_next_turn", "ended", "next", "stop", "int", "same")]
        look("Stop", self.now, ids[0], self.now + 1)
        self.assertEqual(state(), (None, [(ids[0], False)]))
        watch.seat_write(SEAT, unasked=None)
        self.assertTrue(watch.keep(SEAT, "Which shape?", question_id=ids[1]))
        watch.turn_ended(SEAT)
        look("Stop", self.now + 2, ids[2], self.now + 3)
        self.assertEqual(state(), ([ids[1]], [(ids[2], False)]))
        for event, qid, at, next_at in (("Stop", ids[3], self.now + 4, None),
                                        ("Interrupt", ids[4], self.now + 5, None),
                                        ("Stop", ids[5], self.now + 6, self.now + 6)):
            notify.clear(SEAT), watch.seat_write(SEAT, unasked=None)
            look(event, at, qid, next_at)
            self.assertEqual(state(), ([qid], []), event)
        for kind in ("background", "held"):
            found = {"state": "at_prompt", "hooked": "at_prompt", "hooked_event": f"Stop/{kind}",
                     "hooked_at": self.now + 7, "interrupted": True}
            for fresh, expect in (({"event": "UserPromptSubmit", "at": self.now + 8}, (None, [(ids[0], False)])),
                                  ({"event": "Stop", "kind": kind, "at": self.now + 7}, ([ids[0]], []))):
                notify.clear(SEAT), watch.seat_write(SEAT, unasked=None)
                self.assertTrue(watch.keep(SEAT, "Which size?", question_id=ids[0]))
                with patch.object(watch, "hook_facts", return_value=fresh):
                    watch.ask_kept_back(SEAT, "claude", found)
                self.assertEqual(state(), expect, (kind, fresh["event"]))

    def test_dismissed_promotion(self):
        def launch(token, skipped):
            config.update_session(SEAT, codex_launch=token)
            config._write_json(codex.path_for(config.session_record(SEAT)),
                               {"launch": token, "skipped_questions": skipped})

        def kept():
            return [q["id"] for q in watch.questions_kept(watch.seat_read(SEAT).get("unasked"))]

        # a skipped one beside others: the same title under another id, and an id no native one
        skip, same, size, alone, later = (codex.question_id("call_1", n) for n in range(5))
        launch("a" * 32, [skip])
        watch.keep(SEAT, "Which shape?", question_id=same)
        watch.keep(SEAT, "Which shape?", question_id=skip)
        watch.keep(SEAT, "Which size?", question_id=size)
        watch.keep(SEAT, "Which port?", question_id=[])
        watch.turn_ended(SEAT)
        with notify.session_lock(SEAT):
            self.assertTrue(notify.ask_kept(SEAT, ended=True))
        notice = notify.last(SEAT)
        self.assertEqual(notify.questions(notice), ["Which shape?", "Which size?", "Which port?"])
        self.assertEqual((notify.notice_question_ids(notice), kept()), ([same, size], []))

        # all its turn kept skipped on a launch begun since this pass first read the seat's
        # record, one kept since in a turn still going, as a look finds them
        with look.one_look():
            config.session_records()
            with look.aside():
                launch("b" * 32, [alone])
                watch.keep(SEAT, "Which colour?", question_id=alone)
                watch.turn_ended(SEAT)
                watch.keep(SEAT, "Which font?", question_id=later)
            with notify.session_lock(SEAT):
                self.assertFalse(notify.ask_kept(SEAT))
        self.assertEqual((notify.last(SEAT), kept()), (notice, [later]))

    def test_queued_retry_after_reply(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))

        def queue(qid, status):     # its card queued, Discord taking none yet
            self.status = status
            watch.keep(SEAT, "Which shape?", question_id=qid)
            self.looked("counting"), self.looked("counting")
            self.assertEqual(self.card_event()["status"], status)
            self.status = "delivered"
            return self.card_event()["id"]

        def retry(posts):           # once it is due
            self.now += 100000
            notify.retry_pending(log=lambda _: None)
            self.assertEqual(len(self.posts), posts)

        for n, status in enumerate(("pending", "blocked")):
            a, b = (codex.question_id(f"call_{n}", k) for k in range(2))
            stale = queue(a, status)
            notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[a])
            watch.keep(SEAT, "Which shape?", question_id=b)
            retry(2 * n + 1)
            # a crash between queueing its card and marking it sent
            notify._card_write(SEAT, {**notify._card_read(SEAT), "sent": False})
            self.looked("counting")
            self.assertEqual(len(self.posts), 2 * n + 1)
            self.looked("counting")         # a queue of its own from this look on
            retry(2 * n + 1)
            self.assertEqual(notify._read_event(stale)["status"], "disabled")
            self.looked("counting")         # its own minute after that look
            self.assertEqual(self.card_event()["question_ids"], [b])
            self.assertEqual(len(self.posts), 2 * n + 2)
            watch.seat_write(SEAT, unasked=None)
            self.looked("worked-on")

        # one asked still, kept in the chat's notice at its turn's end, another drawn since
        stop = queue(codex.question_id("call_2", 0), "pending")
        watch.turn_ended(SEAT)
        with notify.session_lock(SEAT):
            notify.ask_kept(SEAT)
        watch.keep(SEAT, "Which colour?", question_id=codex.question_id("call_3", 0))
        notice = config.notify_path(SEAT)
        saved = notice.read_text()
        notice.write_text("{")              # unreadable a while
        self.looked("counting")
        retry(5)
        self.assertEqual(notify._read_event(stop)["status"], "pending")
        notice.write_text(saved)
        self.assertEqual(self.looked("worked-on")[0], "needs you")
        retry(6)

    def test_delivery_after_navigation(self):
        from test_codex_queue_navigation import PAGES       # it imports this file's sandbox
        ids = [codex.question_id("call_1", n) for n in range(3)]
        for n, qid in enumerate(ids):
            watch.keep(SEAT, f"Which shape {n}?", question_id=qid)
        self.status = "delivered"
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        three = [WORKING, QUEUED[0], "  ? 3 questions", QUEUED[2], *COMPOSER]
        self.assertEqual([self.looked("three", three)[0] for _ in "ab"], ["needs you"] * 2)
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(notify._card_read(SEAT)["delivered_question_ids"], ids)
        # each page drawing a progress row, and a lone question's footer padded inside its ink
        for name, pane, _ in [*PAGES[2:], ("padded", [*OPEN, f"\x1b[2m{HINT}  \x1b[0m "], "")]:
            if "\x1b[" in pane[-1]:        # a styled capture draws the progress row faint
                pane = [f"\x1b[2m{row}\x1b[0m" if row == "  2 of 3" else row for row in pane]
            self.assertEqual([self.looked(name, pane)[0] for _ in "ab"] + [
                self.looked("worked-on")[0]], ["needs you"] * 2 + ["working"], name)
        self.assertEqual(self.posts, ["🙋 Needs you · " + SEAT])

    def test_whole_raw_rows_binds_prompt_rules_too(self):
        for rule_id, state, prompt in (("prompt.draft", "draft", "› Write tests"),
                                       ("prompt.suggestion", "at_prompt", "› \x1b[2mWrite tests")):
            rules = {"rule": [{"id": rule_id, "state": state, "whole": True, "lines": 2,
                               "rows": r"^Composer controls\n(?:  hint\n){20}› Write tests\Z",
                               "raw_rows": r"\A\x1b\[1mComposer controls\x1b\[0m\n"}]}
            with patch.object(watch.config, "manifest", return_value=rules):
                self.assertEqual(watch.screen_state(
                    "acme", "\x1b[1mComposer controls\x1b[0m\n" + "  hint\n" * 20 + prompt)[0],
                    state, rule_id)
                self.assertIsNone(watch.screen_state(
                    "acme", "Composer controls\n" + "  hint\n" * 20 + prompt)[0], rule_id)

    def test_observed_question_ids(self):
        seat = {"name": SEAT, "attached": False}
        chooser = ["› 1. Allow", "  2. Deny", "  Press enter to confirm?"]

        def keep_only(*pairs):
            watch.seat_write(SEAT, unasked=None)
            for text, qid in pairs:
                watch.keep(SEAT, text, question_id=qid)

        def run_episode(look_rows, confirm, *, launch="%7", after_look=None):
            self.now += notify.CARD_WAIT
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(watch, "pane_text", return_value="\n".join(look_rows) + "\n"):
                watch.announce_state(seat, cfg=self.cfg, look=True, auth_out={}, gh_out={}, token_out={})
                notify.transition(SEAT, now=self.now, seat=seat)
            if after_look:
                after_look()
            self.now += notify.CARD_WAIT
            reads = []
            def capture(target):
                reads.append(target)
                return confirm(target) if callable(confirm) else "\n".join(confirm) + "\n"
            with patch.object(watch, "hook_facts", return_value=self.fact), \
                    patch.object(orch, "launch_pane", return_value=launch) as lp, \
                    patch.object(watch, "pane_text", side_effect=capture):
                notify.transition(SEAT, now=self.now, seat=seat)
            return self.card_event(), reads, lp

        with patch.object(watch.time, "time", side_effect=lambda: self.now), \
                patch.object(notify.time, "time", side_effect=lambda: self.now):
            # Two calls drawing identical controls get distinct outbox question_ids; matching the
            # asking.queued rule works across collapsed/expanded variants and countdown changes.
            id1a, id1b = codex.question_id("call_1", 0), codex.question_id("call_1", 1)
            keep_only(("Which shape?", id1a), ("Which colour?", id1b))
            ev1, reads1, lp1 = run_episode(PANES["counting"], SECOND["last"])
            self.assertEqual((ev1["question_ids"], reads1), ([id1a, id1b], [{**seat, "pane": "%7"}]))
            lp1.assert_called_once_with(SEAT, orch.seat_socket(seat))

            self.looked("worked-on")
            id2 = codex.question_id("call_2", 0)
            keep_only(("Which shape?", id2))
            ev2, _, _ = run_episode(PANES["counting"], PANES["counting"])
            self.assertEqual(ev2["question_ids"], [id2])
            self.assertNotEqual(ev1["question_ids"], ev2["question_ids"])

            for name in ("open", "queued"):   # unknown count or more questions than ids
                self.looked("worked-on")
                event, _, _ = run_episode(PANES["counting"], PANES[name])
                self.assertNotIn("question_ids", event, name)

            # Mutating unasked during pane_text succeeds (no seat lock over tmux) and voids ids.
            self.looked("worked-on")
            id3a, id3b = codex.question_id("call_3", 0), codex.question_id("call_3", 1)
            keep_only(("Which shape?", id3a))
            ev3, _, _ = run_episode(PANES["counting"], lambda _t: (
                watch.keep(SEAT, "Which port?", question_id=id3b), "\n".join(PANES["counting"]) + "\n")[1])
            self.assertNotIn("question_ids", ev3)

            # Blank, gone controls, or another rule defer; lost launch_pane or plain ids verify controls only.
            for confirm in ([""], PANES["worked-on"], chooser):
                self.looked("worked-on")
                self.assertEqual(run_episode(PANES["counting"], confirm)[:2], (None, [{**seat, "pane": "%7"}]))
            for pairs, launch, expect in (([("Which shape?", id3a)], None, [seat]),
                                          ([("Plain question?", None)], "%7", [{**seat, "pane": "%7"}])):
                self.looked("worked-on"), keep_only(*pairs)
                ev, reads, lp = run_episode(PANES["counting"], PANES["counting"], launch=launch)
                self.assertEqual(("question_ids" in ev, reads, lp.called), (False, expect, True))

            # Screen approval cannot bind a chat notice even when words match; Stop chat notice
            # records unresolved question_ids with no pane read and keeps them across retries.
            self.looked("worked-on")
            id5a, id5b = codex.question_id("call_5", 0), codex.question_id("call_5", 1)
            keep_only(("Press enter to confirm?", id5a), ("Which branch?", id5b))
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                notify.ask_kept(SEAT)
            self.now += 1
            notify.answered(SEAT, self.now, replies=[id5b])
            ev_approval, reads_approval, _ = run_episode(chooser, PANES["counting"])
            self.assertEqual(("question_ids" in ev_approval, reads_approval), (False, []))
            notify.forget_card(SEAT)
            self.fact = {"session": SEAT, "event": "Stop", "kind": "", "text": "", "at": self.now}
            with patch.object(notify, "post", side_effect=lambda _p, _f, _m, r: r.update(status="pending") or 0):
                ev_chat, reads_chat, _ = run_episode(
                    COMPOSER, PANES["counting"],
                    after_look=lambda: keep_only(("Press enter to confirm?", codex.question_id("other", 0))))
            self.assertEqual((ev_chat["question_ids"], reads_chat), ([id5a], []))
            self.now += 100000
            with patch.object(watch, "pane_text", side_effect=AssertionError("must not capture")):
                notify.retry_pending(log=lambda _: None)
            self.assertEqual(self.card_event()["question_ids"], [id5a])

    def test_one_delivery_per_pending_question(self):
        seat, mode = {"name": SEAT, "attached": False}, ["delivered"]
        def stub(payload, _files, _message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status=mode[0], message_id=str(len(self.posts)), webhook="sink")
            return 0
        def keep_only(*pairs):
            watch.seat_write(SEAT, unasked=None)
            for text, qid in pairs:
                watch.keep(SEAT, text, question_id=qid)
        def step(rows, *, fact=None):
            self.now += notify.CARD_WAIT
            with patch.object(watch, "hook_facts", return_value=fact or self.fact), \
                    patch.object(orch, "launch_pane", return_value="%7"), \
                    patch.object(watch, "pane_text", return_value="\n".join(rows) + "\n"):
                ans = watch.announce_state(seat, cfg=self.cfg, look=True,
                                           auth_out={}, gh_out={}, token_out={})
                notify.transition(SEAT, now=self.now, seat=seat)
            return ans["word"]
        episode = lambda rows, *, fact=None: (step(rows, fact=fact), step(rows, fact=fact))[1]
        counts = lambda: (len(self.posts), len(list(notify.outbox().glob("*.json"))),
                          notify._card_read(SEAT).get("sent"))

        with patch.object(notify, "post", side_effect=stub), \
                patch.object(watch.time, "time", side_effect=lambda: self.now), \
                patch.object(notify.time, "time", side_effect=lambda: self.now):
            id1a, id1b = codex.question_id("call_1", 0), codex.question_id("call_1", 1)
            keep_only(("Which shape?", id1a), ("Which colour?", id1b))
            # Disabled and pending-retired-without-delivery are not proof of delivery.
            for non_delivered in ("disabled", "pending"):
                mode[0] = non_delivered
                episode(PANES["queued"])
                self.assertEqual((step(PANES["worked-on"]), notify._card_read(SEAT).get("delivered_question_ids")), ("working", None))
            mode[0] = "delivered"
            self.assertEqual((episode(PANES["queued"]), counts()), ("needs you", (3, 3, True)))

            # Multiple card gaps and intermediate words produce no duplicate or extra event.
            self.assertEqual((step(PANES["worked-on"]), notify._card_read(SEAT)["delivered_question_ids"]), ("working", [id1a, id1b]))
            self.assertEqual((episode(PANES["queued"]), counts()), ("needs you", (3, 3, False)))
            self.assertEqual(step(PANES["worked-on"]), "working")
            for name, rows in SECOND.items():
                self.assertEqual((episode(rows), counts()), ("needs you", (3, 3, False)), name)
                self.assertEqual(step(PANES["worked-on"]), "working")
            watch.seat_write(SEAT, usage_wait={"until": self.now + 600, "reason": "limit", "since": self.now})
            self.assertEqual(step(PANES["worked-on"]), "out of usage")
            watch.seat_write(SEAT, usage_wait=None)
            expanded = lambda n, *body: [WORKING, QUEUED[0], "\x1b[2m  ↳ Check changelog\x1b[0m",
                                         f"\x1b[2m  1 of {n}\x1b[0m", *(body or OPEN[1:]), HINT + "   shift+← next question"]
            self.assertEqual((episode(expanded(2)), counts()), ("needs you", (3, 3, False)))
            # A 3rd un-ID'd question alerts even if title text contains `1 of 2`.
            watch.keep(SEAT, "Which legacy option?")
            self.assertEqual((step(expanded(3, "\x1b[36m  Check page?\x1b[0m", "", "\x1b[36m  1 of 2\x1b[0m", *OPEN[2:])), counts()),
                             ("needs you", (4, 4, True)))

            # Remaining subset stays quiet; plain Stop question isn't on UI; extra visible UI question alerts.
            notify.answered(SEAT, self.now, replies=[id1b])
            self.assertEqual((step(PANES["worked-on"]), notify._card_read(SEAT)["delivered_question_ids"]), ("working", [id1a]))
            keep_only(("Which shape?", id1a), ("Plain question?", None))
            self.assertEqual((episode(PANES["counting"]), counts()), ("needs you", (4, 4, False)))
            self.assertEqual(step(PANES["worked-on"]), "working")
            self.assertEqual((episode(PANES["open-last"]), counts()), ("needs you", (4, 4, False)))
            narrow = [*OPEN[1:], "  enter submit", "  ^] skip", "  shift+→ main…", "  shift+← queued…"]
            self.assertEqual((step(narrow), counts()), ("needs you", (4, 4, False)))
            self.assertEqual((step(PANES["open"]), counts()), ("needs you", (5, 5, True)))
            self.assertEqual(step(PANES["worked-on"]), "working")
            self.assertEqual((episode(PANES["queued"]), counts()), ("needs you", (6, 6, True)))

            # Crossing UI -> Stop on the same id does not repeat; a mixed chat notice does.
            keep_only(("Which shape?", id1a))
            self.assertEqual(step(PANES["worked-on"]), "working")
            stop = {"session": SEAT, "event": "Stop", "kind": "", "text": "", "at": self.now}
            self.assertEqual((episode(COMPOSER, fact=stop), counts()), ("needs you", (6, 6, False)))
            with notify.session_lock(SEAT):
                notify._said(SEAT, "needs", "Plain follow-up?")
            self.assertEqual((step(COMPOSER, fact=stop), counts()), ("needs you", (7, 7, True)))

            # Clearing prunes delivered ids; retry-delivered suppresses; a later new id alerts.
            notify.clear(SEAT)
            self.assertEqual((step(PANES["worked-on"]), notify._card_read(SEAT).get("delivered_question_ids")), ("working", None))
            id2, id3 = codex.question_id("call_2", 0), codex.question_id("call_3", 0)
            keep_only(("Which port?", id2))
            mode[0] = "pending"
            episode(PANES["counting"])
            mode[0] = "delivered"
            self.now += 100000
            notify.retry_pending(log=lambda _: None)
            self.assertEqual(step(PANES["worked-on"]), "working")
            self.assertEqual((episode(PANES["counting"]), counts()), ("needs you", (9, 8, False)))
            self.assertEqual(step(PANES["worked-on"]), "working")
            keep_only(("Which port?", id2), ("Which host?", id3))
            self.assertEqual((episode(PANES["queued"]), counts()), ("needs you", (10, 9, True)))

    def test_pending_survives(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))

        def queue_pair(call, status="pending"):
            old, new = codex.question_id(f"old_{call}", 0), codex.question_id(f"new_{call}", 0)
            watch.keep(SEAT, "Unrelated?", question_id=old)
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                notify.ask_kept(SEAT)
            watch.keep(SEAT, "Question?", question_id=new)
            self.status = status
            self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
            ev = self.card_event()
            self.assertEqual((ev["status"], ev["question_ids"]), (status, [new]))
            return old, new, ev

        def retry(sink=None):
            self.status, self.now = "delivered", self.now + 100000
            with patch.dict(os.environ, {notify.SINK_ENV: sink} if sink else {}):
                notify.retry_pending(log=lambda _: None)

        # Unrelated Stop resolution (pending, blocked, selective clear, and Stop handoff).
        reply = lambda *ids: notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=list(ids))
        card = lambda: (self.card_event()["id"], self.card_event()["status"], len(self.posts))
        for n, (status, pass_before, sink, handoff, resolve) in enumerate((
            ("pending", True, None, False, lambda o: reply(o)),
            ("blocked", False, "http://127.0.0.1/fixed", False, lambda o: reply(o)),
            ("pending", True, None, False, lambda _o: notify.clear(SEAT, notice="Unrelated?")),
            ("pending", False, None, False, lambda _o: notify.clear(SEAT, prefix="Unrelated?")),
            ("pending", True, None, True, lambda o: reply(o)),
            ("pending", False, None, True, lambda o: reply(o)),
        ), 1):
            old, new, ev = queue_pair(n, status)
            resolve(old)
            self.assertEqual((notify._read_event(ev["id"])["status"], notify.last(SEAT)), (status, None))
            before = len(self.posts)
            step = lambda: (self.fact.update(event="Stop", at=self.now + 1) or self.looked("idle", pane=COMPOSER)[0]
                            if handoff else self.looked("counting")[0])
            if pass_before:
                self.assertEqual((step(), card()), ("needs you", (ev["id"], status, before)))
            retry(sink)
            self.assertEqual(card(), (ev["id"], "delivered", before + 1))
            self.assertEqual((step(), card()), ("needs you", (ev["id"], "delivered", before + 1)))
            if handoff:
                self.assertEqual(notify.notice_question_ids(notify.last(SEAT)), [new])
            self.fact["event"] = "UserPromptSubmit"
            notify.clear(SEAT), self.assertEqual(self.looked("worked-on")[0], "working")

        # Real final reply, complete settlement, Stop-handoff reply, and leaving needs you retire normally.
        for n, settle in enumerate((
            lambda o, q: reply(o, q), lambda _o, _q: notify.clear(SEAT),
            lambda o, q: (reply(o), self.fact.update(event="Stop", at=self.now + 1),
                          self.looked("idle", pane=COMPOSER), reply(q)),
            lambda o, _q: (reply(o), self.assertEqual(self.looked("worked-on")[0], "working")),
        ), 7):
            old, new, ev = queue_pair(n)
            before = len(self.posts)
            settle(old, new)
            self.assertEqual(notify._read_event(ev["id"])["status"], "disabled")
            retry()
            self.assertEqual(len(self.posts), before)
            self.fact["event"] = "UserPromptSubmit"
            notify.clear(SEAT), self.assertEqual(self.looked("worked-on")[0], "working")

    def test_pending_returns(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        notice_path = config.notify_path(SEAT)
        real_read = config.parsed.read

        def queue_stop(call, status="pending"):
            ids = [codex.question_id(call, 0), codex.question_id(call, 1)]
            watch.seat_write(SEAT, unasked=None, closed_by_owner=None, stopped_at=None)
            notice_path.unlink(missing_ok=True)
            self.fact["event"] = "UserPromptSubmit"
            self.looked("worked-on")
            watch.keep(SEAT, "Which size?", question_id=ids[0])
            watch.keep(SEAT, "Which shape?", question_id=ids[1])
            self.status = status
            self.looked("queued"), self.looked("queued")
            ev = self.card_event()
            self.assertEqual((ev["status"], ev["question_ids"]), (status, ids))
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                notify.ask_kept(SEAT)
            self.fact["event"] = "Stop"
            return ids, ev

        def retry(sink=None):
            self.status, self.now = "delivered", self.now + 100000
            with patch.dict(os.environ, {notify.SINK_ENV: sink} if sink else {}):
                notify.retry_pending(log=lambda _: None)

        # Corrupt Stop notice during working poll defers retirement for pending and blocked events,
        # never sends while unreadable, and lets retry_pending deliver after recovery.
        for status, sink in (("pending", None), ("blocked", "http://127.0.0.1/fixed")):
            _ids, ev = queue_stop(f"corrupt_{status}", status)
            saved = notice_path.read_text()
            notice_path.write_text("{")
            logs = []
            before = len(self.posts)
            self.assertEqual(self.looked("worked-on", log=logs.append)[0], "working")
            self.assertEqual(notify._read_event(ev["id"])["status"], status)
            self.assertTrue(logs)
            retry(sink)
            self.assertEqual((notify._read_event(ev["id"])["status"], len(self.posts)), (status, before))
            notice_path.write_text(saved)
            self.assertEqual(self.looked("worked-on")[0], "needs you")
            retry(sink)
            self.assertEqual((notify._read_event(ev["id"])["status"], len(self.posts)),
                             ("delivered", before + 1))

        # I/O failure on notify_path defers (working, idle, and second-read failure recovering by
        # the authoritative check); a successfully read withdrawal (resolved notice) retires normally.
        _ids, ev = queue_stop("io_fail")
        def fail_io(path, parse, **kw):
            if os.fspath(path) == os.fspath(notice_path):
                raise OSError("io")
            return real_read(path, parse, **kw)
        with patch.object(config.parsed, "read", side_effect=fail_io):
            self.assertEqual(self.looked("worked-on", log=lambda _: None)[0], "working")
            self.assertEqual(self.looked("idle", pane=COMPOSER, log=lambda _: None)[0], "idle")
        self.assertEqual(notify._read_event(ev["id"])["status"], "pending")
        reads = [0]
        def fail_second(path, parse, **kw):
            if os.fspath(path) == os.fspath(notice_path):
                reads[0] += 1
                if reads[0] == 2:
                    raise OSError("transient")
            return real_read(path, parse, **kw)
        with patch.object(config.parsed, "read", side_effect=fail_second):
            self.assertEqual(notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False}), 0)
        self.assertEqual((reads[0], notify._read_event(ev["id"])["status"], notify._card_read(SEAT)["word"]),
                         (3, "pending", "needs you"))
        raw = json.loads(notice_path.read_text())
        notice_path.write_text(json.dumps({**raw, "answered_at": raw["time"] + 1}) + "\n")
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(notify._read_event(ev["id"])["status"], "disabled")

        # Explicitly closed and done still retire even when the Stop notice is unreadable.
        _ids, ev_closed = queue_stop("closed")
        notice_path.write_text("{")
        orch.mark_owner_closed(SEAT)
        self.assertEqual(notify.transition(SEAT, now=self.now, seat={"name": SEAT, "resumable": True}), 0)
        self.assertEqual((notify._card_read(SEAT)["word"], notify._read_event(ev_closed["id"])["status"]),
                         ("idle", "disabled"))
        _ids, ev_done = queue_stop("done")
        notice_path.write_text("{")
        with patch.object(watch, "session_state",
                          return_value={"word": "done", "reason": "done", "since": self.now}):
            self.assertEqual(notify.transition(SEAT, now=self.now, seat={"name": SEAT}), 0)
        self.assertEqual((notify._card_read(SEAT)["word"], notify._read_event(ev_done["id"])["status"]),
                         ("done", "disabled"))

        # Explicit `ak notify needs` is unaffected by the poll guard; a damaged Stop notice missing
        # `text` does not crash `tick_cards` or block later seats.
        _ids, ev_cmd = queue_stop("explicit_cmd")
        live = {"name": SEAT, "attached": False}
        with patch.object(watch, "hook_facts", return_value=self.fact), \
                patch.object(watch, "pane_text", return_value="\n".join(PANES["worked-on"]) + "\n"):
            self.assertEqual(watch.announce_state(live, cfg=self.cfg, look=True,
                                                  auth_out={}, gh_out={}, token_out={})["word"], "needs you")
        wrote, real_record = [False], notify.record
        def record_then_fail(*a, **kw):
            real_record(*a, **kw)
            wrote[0] = True
        def fail_after_write(path, parse, **kw):
            if wrote[0] and os.fspath(path) == os.fspath(notice_path):
                raise OSError("transient")
            return real_read(path, parse, **kw)
        with patch.dict(os.environ, {"AGENTKIT_SESSION": ""}), \
                patch.object(notify, "record", side_effect=record_then_fail), \
                patch.object(config.parsed, "read", side_effect=fail_after_write):
            self.assertEqual(notify.main(["needs", "--session", SEAT, "Which color?"]), 0)
        self.assertEqual((notify._card_read(SEAT)["word"], notify._read_event(ev_cmd["id"])["status"]),
                         ("working", "disabled"))

        _ids, ev_summary = queue_stop("missing_summary")
        saved = notice_path.read_text()
        raw = json.loads(saved)
        raw.pop("text")
        notice_path.write_text(json.dumps(raw))
        before = len(self.posts)
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(notify._read_event(ev_summary["id"])["status"], "pending")
        retry()
        self.assertEqual((notify._read_event(ev_summary["id"])["status"], len(self.posts)),
                         ("delivered", before + 1))

        with patch.object(notify.secrets, "token_hex", return_value="a" * 32):
            _ids, ev_bad = queue_stop("damaged_json")
        raw = json.loads(notice_path.read_text())
        notice_path.write_text(json.dumps({"kind": raw["kind"], "time": raw["time"],
                                           "question_ids": raw["question_ids"]}))
        self.assertLess(ev_bad["id"], notify._page_id("build"))
        self.assertEqual(notify.page("build", "Check build", "Build is waiting", happened=True), 1)
        retry()
        self.assertEqual(notify._read_event(ev_bad["id"])["status"], "pending")
        self.assertTrue(notify.paged("build"))
        with patch.object(watch, "hook_facts", return_value=self.fact), \
                patch.object(watch, "pane_text", return_value="\n".join(PANES["worked-on"]) + "\n"):
            self.assertEqual(watch.announce_state(live, cfg=self.cfg, look=True,
                                                  auth_out={}, gh_out={}, token_out={})["word"], "working")
        other = "fix-ui"
        config.save_session(self.cfg, other, "astra", ["astra"], {"cwd": str(self.root)})
        with patch.object(orch, "listing", return_value=[live, {"name": other, "attached": False}]):
            notify.tick_cards(log=lambda _: None)
        self.assertEqual(notify._card_read(other).get("word"), "idle")

        # Valid working frame without a Stop notice retires the pending event; the same question
        # reappearing delivers once after a fresh minute and does not duplicate.
        watch.seat_write(SEAT, unasked=None, closed_by_owner=None, stopped_at=None)
        notice_path.unlink(missing_ok=True)
        self.fact["event"] = "UserPromptSubmit"
        self.looked("worked-on")
        ids = [codex.question_id("fresh", 0), codex.question_id("fresh", 1)]
        watch.keep(SEAT, "Which size?", question_id=ids[0])
        watch.keep(SEAT, "Which shape?", question_id=ids[1])
        self.status = "pending"
        self.looked("queued"), self.looked("queued")
        stale = self.card_event()
        self.assertEqual((stale["status"], stale["question_ids"]), ("pending", ids))
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual(notify._read_event(stale["id"])["status"], "disabled")
        self.status = "delivered"
        before = len(self.posts)
        self.assertEqual(self.looked("queued")[0], "needs you")
        self.assertEqual(len(self.posts), before)
        self.now -= 1
        self.assertEqual(self.looked("queued")[0], "needs you")
        self.assertEqual(len(self.posts), before)
        self.assertEqual(self.looked("queued")[0], "needs you")
        self.assertEqual((len(self.posts), self.card_event()["status"], self.card_event()["question_ids"]),
                         (before + 1, "delivered", ids))
        self.assertEqual(self.looked("worked-on")[0], "working")
        self.assertEqual([self.looked("queued")[0] for _ in "ab"], ["needs you"] * 2)
        retry()
        self.assertEqual(len(self.posts), before + 1)

    def test_receipt_before_history(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(notify.time, "time", side_effect=lambda: self.now))
        real_owner_time, seen = history.owner_time, []
        def record_time(kind, at, waited=None, *, session=None, log=None):
            if kind == "paged":
                ev = self.card_event()
                self.assertEqual((ev["status"], session), ("delivered", SEAT))
                with (notify.outbox() / ".lock").open("a") as fh, notify.name_lock(SEAT, wait=False) as free:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertFalse(free)
                seen.append((ev["id"], at))
            return real_owner_time(kind, at, waited, session=session, log=log)
        def queue(call, status):
            watch.seat_write(SEAT, unasked=None)
            self.looked("worked-on")
            qid = codex.question_id(call, 0)
            watch.keep(SEAT, "Which shape?", question_id=qid)
            self.status = status
            self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
            ev = self.card_event()
            self.assertEqual((ev["status"], ev["question_ids"]), (status, [qid]))
            return ev
        def poll(posts, paged):
            self.assertEqual(self.looked("counting")[0], "needs you")
            notify.retry_pending(log=lambda _: None)
            self.assertEqual((len(self.posts), len(seen)), (posts, paged))
        def fail_remember(*_a, **_kw):
            self.now += 5
            raise OSError("disk")
        with patch.object(history, "owner_time", side_effect=record_time):
            fresh = queue("fresh", "delivered")
            self.assertEqual((len(self.posts), seen), (1, [(fresh["id"], self.now)]))
            poll(1, 1)
            retried = queue("retry", "pending")
            notify.retry_pending(log=lambda _: None)    # resting in backoff
            self.assertEqual((len(self.posts), len(seen)), (2, 1))
            self.status, self.now = "delivered", retried["next_attempt"]
            notify.retry_pending(log=lambda _: None)
            self.assertEqual((len(self.posts), seen[-1]), (3, (retried["id"], self.now)))
            poll(3, 2)
            failed = queue("remember", "pending")
            self.status, self.now = "delivered", failed["next_attempt"]
            post_at, logs = self.now, []
            with patch.object(notify, "_remember_retry", side_effect=fail_remember):
                notify.retry_pending(log=logs.append)
            self.assertEqual((bool(logs), len(self.posts), seen[-1]), (True, 5, (failed["id"], post_at)))
            poll(5, 3)
            self.assertEqual([r[0] for r in history.owner(0, self.now + 1) if r[1] == "paged"],
                             [at for _, at in seen])

    def test_release_notice_ids(self):
        self.status, ids = "delivered", [codex.question_id("call_one", i) for i in range(2)]
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(watch.time, "time", side_effect=lambda: self.now))

        def ask(turn, text, posts):
            native = ["acme", turn]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": native})
            questions = [(f"{text} {i}?", qid) for i, qid in enumerate(ids)]
            self.assertTrue(watch.keep_questions(SEAT, questions, (native, False)))
            self.assertEqual([self.looked("queued")[0] for _ in "ab"], ["needs you"] * 2)
            self.assertEqual((len(self.posts), notify.terminal_notice.call_count), (posts, posts))
            self.assertEqual(self.card_event()["question_ids"], ids)
            self.assertEqual(self.looked("worked-on")[0], "working")
            self.assertEqual(notify._card_read(SEAT)["delivered_question_ids"], ids)
            watch.turn_ended(SEAT)
            with notify.session_lock(SEAT):
                self.assertTrue(notify.ask_kept(SEAT, ended=True))
            self.assertEqual(notify.notice_question_ids(notify.last(SEAT)), ids)
            self.assertEqual(notify._pending_question_ids(SEAT), [])

        ask("first", "Which shape?", 1)
        lock, failed = watch.seat_lock, []
        def fail_first_lock_after_answer(name):
            if not failed and notify.last(name) is None:
                failed.append(True)
                raise OSError("no locks available")
            return lock(name)
        with patch.object(watch, "seat_lock", side_effect=fail_first_lock_after_answer):
            self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        self.assertIsNone(notify.last(SEAT))
        self.assertNotIn("delivered_question_ids", notify._card_read(SEAT))
        self.now += 2
        ask("second", "Which size?", 2)
        reply = self.now + 1
        card = {**notify._card_read(SEAT), "since": reply + 10}
        notify._card_write(SEAT, card)
        with patch.object(notify, "record", side_effect=OSError("disk")), self.assertRaises(OSError):
            notify.answered(SEAT, reply, replies=ids[:1])
        self.assertEqual(notify._card_read(SEAT), card)
        write = notify._card_write
        def write_locked(name, data):
            if data.get("delivered_question_ids") != notify._card_read(name).get("delivered_question_ids"):
                with config.seat_file_lock(config.seat_state_path(name).with_suffix(".lock"), wait=False) as free:
                    self.assertFalse(free)    # a hook could keep the same id after the pending check
            write(name, data)
        with patch.object(notify, "_card_write", side_effect=write_locked):
            self.assertTrue(notify.answered(SEAT, reply + 1, typed=reply, replies=ids[:1]))
        self.assertEqual(notify.notice_question_ids(notify.last(SEAT)), ids[1:])
        self.assertEqual(notify._card_read(SEAT), {**card, "delivered_question_ids": ids[1:], "told": {"Which size? 1?": card["told"]["Which size? 1?"]}})
        self.now = reply + 2
        self.assertTrue(watch.keep(SEAT, "Which port?", question_id=ids[1]))
        self.assertTrue(notify.answered(SEAT, self.now, typed=reply, replies=ids[1:]))
        self.assertEqual(notify._card_read(SEAT)["delivered_question_ids"], ids[1:])

    def test_release_answered_ids(self):
        self.status, ids, other = "delivered", [codex.question_id("call_one", i) for i in range(2)], codex.question_id("other", 0)
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        for mod in (watch, notify):
            self.stack.enter_context(patch.object(mod.time, "time", side_effect=lambda: self.now))
        def ask(turn, text, qids=ids):
            self.now += 1
            native = ["acme", turn]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": native})
            self.assertTrue(watch.keep_questions(SEAT, [(text, qid) for qid in qids], (native, False)))
        def deliver(posts):
            self.assertEqual(([self.looked("queued")[0] for _ in "ab"], len(self.posts), notify.terminal_notice.call_count,
                              self.card_event()["question_ids"], self.looked("worked-on")[0], notify._card_read(SEAT)["delivered_question_ids"]),
                             (["needs you"] * 2, posts, posts, ids, "working", ids))
        # Partial answer prunes only the removed id; raw/unmatched replies, standing notice, unrelated ids and other fields stay.
        ask("first", "Which shape?"), deliver(1)
        card = {**notify._card_read(SEAT), "delivered_question_ids": [*ids, other], "delivered_form": ["f1"]}
        notify._card_write(SEAT, card)
        self.assertEqual((notify.answered(SEAT, self.now + 1), notify.answered(SEAT, self.now + 1, replies=[other]), notify._card_read(SEAT)), (False, False, card))
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=[ids[0]]), notify._card_read(SEAT)), (True, {**card, "delivered_question_ids": [ids[1], other], "told": {}}))
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Standing?", at=self.now + 10, question_ids={"Standing?": ids[1]})
        self.assertEqual((notify.answered(SEAT, self.now + 2, typed=self.now + 1, replies=[ids[1]]), notify._card_read(SEAT)["delivered_question_ids"]), (True, [ids[1], other]))
        notify.clear(SEAT), notify.forget_card(SEAT)
        # Full answer releases carried ids before wait logging (even if next turn reuses them) and from conversation; old replays stay quiet.
        ask("second", "Which shape?"), deliver(2)
        reply_at, owner_time, injected = self.now + 1, notify.history.owner_time, []
        def keep_during_log(kind, *a, **kw):
            if kind == "answered" and not injected:
                self.assertEqual((notify._pending_question_ids(SEAT), "delivered_question_ids" in notify._card_read(SEAT)), ([], False))
                self.now = reply_at
                ask("third", "Which size?"), injected.append(True)
            return owner_time(kind, *a, **kw)
        with patch.object(notify.history, "owner_time", side_effect=keep_during_log):
            self.assertEqual((notify.answered(SEAT, reply_at, replies=ids), bool(injected), "delivered_question_ids" in notify._card_read(SEAT)), (True, True, False))
        deliver(3)
        replied_at, seat = self.now + 1, (orch.harness_plugin("codex"), {}, str(self.root), "thread-1")
        with patch.object(notify, "conversation_of", return_value=seat), patch.object(notify, "owner_messages", return_value=[{"at": replied_at, "replies": ids}]):
            self.assertEqual((notify.answer_written(SEAT, at=replied_at), "delivered_question_ids" in notify._card_read(SEAT)), (True, False))
            self.now = replied_at
            ask("fourth", "Which port?"), deliver(4)
            self.assertEqual((notify.answer_written(SEAT, at=self.now + 1), notify._card_read(SEAT)["delivered_question_ids"], [self.looked("queued")[0] for _ in "ab"], len(self.posts), notify.terminal_notice.call_count), (False, ids, ["needs you"] * 2, 4, 4))
        # Delayed reply whose Stop promotion collapses duplicate next-turn questions still releases the unasked id; card errors stay safe.
        self.looked("worked-on")
        delayed = self.now + 1
        self.now = delayed
        ask("fifth", "Which size?")
        self.now += 1
        watch.turn_ended(SEAT)
        with patch.object(notify, "conversation_of", return_value=seat), patch.object(notify, "owner_messages", return_value=[{"at": delayed, "replies": ids}]):
            self.assertEqual((notify.answer_written(SEAT, at=self.now), notify._pending_question_ids(SEAT), notify.notice_question_ids(notify.last(SEAT)), notify._card_read(SEAT)["delivered_question_ids"]), (True, [], ids[1:], ids[1:]))
        ask("sixth", "Which host?", [ids[0]])
        self.assertEqual(([self.looked("counting")[0] for _ in "ab"], len(self.posts), notify.terminal_notice.call_count), (["needs you"] * 2, 5, 5))
        notify.clear(SEAT, notice="Which size?")
        self.assertEqual((self.looked("worked-on")[0], notify._card_read(SEAT)["delivered_question_ids"]), ("working", [ids[0]]))
        with patch.object(notify, "_card_write", side_effect=OSError("disk")):
            self.assertEqual((notify.answered(SEAT, self.now + 1, replies=[ids[0]]), notify._pending_question_ids(SEAT), notify._card_read(SEAT)["delivered_question_ids"]), (True, [], [ids[0]]))
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Other?", at=self.now)
        watch.keep(SEAT, "Nested?", question_id=other)
        depth = notify.sys.getrecursionlimit() * 100
        config.card_path(SEAT).write_text('{"word":"working","detail":' + "[" * depth + "0" + "]" * depth + "}")
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=[other]), notify._pending_question_ids(SEAT), notify.last(SEAT)["text"]), (True, [], "Other?"))
        watch.keep(SEAT, "Corrupt?", question_id=other)
        config.card_path(SEAT).write_text("{")
        self.assertEqual((notify.answered(SEAT, self.now + 1, typed=self.now + 1, replies=[other]), notify._pending_question_ids(SEAT)), (True, []))

    def test_keep_reused_id_during_kept_answer_prune(self):
        self.status, qid = "delivered", codex.question_id("call_one", 0)
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(watch.time, "time", side_effect=lambda: self.now))

        def start(stop):
            notify.clear(SEAT), notify.forget_card(SEAT)
            self.posts.clear(), notify.terminal_notice.reset_mock()
            watch.seat_write(SEAT, unasked=None)
            self.now += 1
            self.assertTrue(watch.keep(SEAT, "Which shape?", question_id=qid))
            self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
            self.assertEqual(self.card_event()["question_ids"], [qid])
            self.assertEqual(self.looked("worked-on")[0], "working")
            if stop:
                watch.turn_ended(SEAT)
                with notify.session_lock(SEAT):
                    self.assertTrue(notify.ask_kept(SEAT, ended=True))
                self.now += 1
                self.assertTrue(watch.keep(SEAT, "Which size?", question_id=qid))

        for path in ("initial", "callback"):
            with self.subTest(path=path):
                start(stop=path == "callback")
                at, attempted, injected = self.now + 1, [], []
                record_fn, card_read = notify.record, notify._card_read

                def keep_when_free():
                    with config.seat_file_lock(config.seat_state_path(SEAT).with_suffix(".lock"), wait=False) as free:
                        pass
                    if free and not injected and not notify._pending_question_ids(SEAT):
                        self.now = at + 1
                        self.assertTrue(watch.keep(SEAT, "Which shape?", question_id=qid))
                        injected.append(True)

                def record_and_keep(session, kind, text, **extra):
                    keep_when_free()
                    return record_fn(session, kind, text, **extra)

                def read_and_keep(session):
                    if (not attempted and notify.last(SEAT) is None
                            and qid in (card_read(session).get("delivered_question_ids") or [])):
                        attempted.append(True)
                        keep_when_free()
                    return card_read(session)

                target, interleave = (("_card_read", read_and_keep) if path == "initial"
                                      else ("record", record_and_keep))
                with patch.object(notify, target, side_effect=interleave):
                    self.assertTrue(notify.answered(SEAT, at, replies=[qid]))
                self.assertTrue(injected)
                self.assertIsNone(notify.last(SEAT))
                self.assertEqual(notify._pending_question_ids(SEAT), [qid])
                self.assertEqual(notify._card_read(SEAT).get("delivered_question_ids"), [qid])
                self.assertEqual([self.looked("counting")[0] for _ in "ab"], ["needs you"] * 2)
                self.assertEqual((len(self.posts), notify.terminal_notice.call_count), (1, 1))

        # Kept-answer card pruning holds the seat lock while writing so a hook cannot race the check.
        start(stop=False)
        write, saw_write = notify._card_write, []

        def write_locked(name, data):
            if data.get("delivered_question_ids") != notify._card_read(name).get("delivered_question_ids"):
                with config.seat_file_lock(config.seat_state_path(name).with_suffix(".lock"), wait=False) as free:
                    self.assertFalse(free)
                saw_write.append(True)
            write(name, data)

        with patch.object(notify, "_card_write", side_effect=write_locked):
            self.assertTrue(notify.answered(SEAT, self.now + 1, replies=[qid]))
        self.assertTrue(saw_write)
        self.assertNotIn("delivered_question_ids", notify._card_read(SEAT))

    def test_terminal_distinct(self):
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        self.stack.enter_context(patch.object(watch.time, "time", side_effect=lambda: self.now))
        ids = [codex.question_id("call_once", i) for i in range(2)]
        other = codex.question_id("call_other", 0)

        def ask(turn, qids=ids):
            self.now += 2
            native = ["acme", turn]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": native})
            self.assertTrue(watch.keep_questions(
                SEAT, [(f"{turn} size {i}?", qid) for i, qid in enumerate(qids)], (native, False)))

        def alert(pane="queued", *, toasts, posts, status=None):
            self.assertEqual([self.looked(pane)[0] for _ in "ab"], ["needs you"] * 2)
            self.assertEqual((notify.terminal_notice.call_count, len(self.posts)), (toasts, posts))
            if status is not None:
                self.assertEqual(self.card_event()["status"], status)

        # Same identified queue after a gap with webhook pending sends one toast and retries Discord.
        notify.terminal_notice.return_value, self.status = True, "pending"
        ask("first"), alert(toasts=1, posts=1, status="pending")
        self.assertEqual((self.looked("worked-on")[0], "terminal_queue" in notify._card_read(SEAT),
                          "delivered_question_ids" in notify._card_read(SEAT)), ("working", True, False))
        self.status = "delivered"
        alert(toasts=1, posts=2, status="delivered")
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        self.assertEqual((self.looked("worked-on")[0], "terminal_queue" in notify._card_read(SEAT)), ("working", False))

        # Failed terminal write does not suppress a later toast; explicit wait=0 still toasts.
        ask("retry_toast")
        notify.terminal_notice.return_value, self.status = False, "pending"
        alert(toasts=2, posts=3)
        self.assertNotIn("terminal_queue", notify._card_read(SEAT))
        self.looked("worked-on")
        notify.terminal_notice.return_value = True
        alert(toasts=3, posts=4)
        self.looked("worked-on")
        self.assertEqual((self.looked("queued", wait=0)[0], notify.terminal_notice.call_count, len(self.posts)),
                         ("needs you", 4, 5))
        self.looked("worked-on")
        self.status = "delivered"
        alert(toasts=4, posts=6)

        # Fresh turn reusing the same ids and a newly kept different question both alert again.
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        self.looked("worked-on")
        self.status = "pending"
        ask("fresh_a"), alert(toasts=5, posts=7)
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        ask("fresh_b"), alert(toasts=6, posts=8)
        self.looked("worked-on")
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        ask("other", [other])
        self.status = "delivered"
        alert("counting", toasts=7, posts=9)

    def test_active_answer_reuse(self):
        self.status, notify.terminal_notice.return_value = "delivered", True
        self.stack.enter_context(patch.object(orch, "launch_pane", return_value="%7"))
        for mod in (watch, notify):
            self.stack.enter_context(patch.object(mod.time, "time", side_effect=lambda: self.now))
        ids, other = [codex.question_id("call_once", i) for i in range(2)], codex.question_id("call_other", 0)
        def ask(turn, qids=ids):
            self.now += 2
            native = ["acme", turn]
            config.write_latch(config.stop_path(SEAT), {"session": SEAT, "turn": self.now, "native_turn": native})
            self.assertTrue(watch.keep_questions(SEAT, [(f"{turn} size {i}?", qid) for i, qid in enumerate(qids)], (native, False)))
            return self.now
        def alert(pane, count):
            self.assertEqual(([self.looked(pane)[0], self.looked(pane, advance=notify.CARD_WAIT - 1)[0]],
                              len(self.posts), notify.terminal_notice.call_count), (["needs you"] * 2, count - 1, count - 1))
            self.assertEqual(([self.looked(pane, advance=1)[0], self.looked(pane)[0]],
                              len(self.posts), notify.terminal_notice.call_count), (["needs you"] * 2, count, count))

        # Full native answer releases an active delivered queue before the next poll while keeping history intact.
        ask("first"), alert("queued", 1)
        first_ev = self.card_event()
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=ids), notify._read_event(first_ev["id"])), (True, first_ev))
        ask("second"), alert("queued", 2)
        self.assertEqual(self.card_event()["question_ids"], ids)
        # Partial reply keeps the remaining question quiet; answering its last id releases the queue for reuse.
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=ids[:1]), [self.looked("counting")[0] for _ in "ab"],
                          len(self.posts), notify.terminal_notice.call_count), (True, ["needs you"] * 2, 2, 2))
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids[1:])), ask("third"), alert("queued", 3)
        # Answering a later kept question after the delivered queue still releases those ids for reuse.
        ask("third_extra", [other])
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=[other]))
        ask("fourth"), alert("queued", 4)
        # Standing notice stays quiet after the queue is answered, then answering it releases reused ids.
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Deploy?", at=self.now)
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=ids), [self.looked("queued")[0] for _ in "ab"],
                          len(self.posts), notify.terminal_notice.call_count), (True, ["needs you"] * 2, 4, 4))
        self.assertTrue(notify.answered(SEAT, self.now + 1)), ask("fifth"), alert("queued", 5)
        # Upgrade after an old answered notice does not turn a conversation-settled next queue into history.
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=ids))
        installed = self.now + 100
        self.now = installed + 50
        with patch.object(notify, "installed_at", return_value=installed):
            self.looked("worked-on"), ask("sixth"), alert("queued", 6)
            replied, seat = self.now + 1, (orch.harness_plugin("codex"), {}, str(self.root), "thread-1")
            with patch.object(notify, "conversation_of", return_value=seat), patch.object(notify, "owner_messages", return_value=[{"at": replied, "replies": ids}]):
                self.assertTrue(notify.answer_written(SEAT, at=replied))
                asked = ask("seventh")
                alert("queued", 7)
                self.assertEqual((notify.answer_written(SEAT, at=self.now + 1), [self.looked("queued")[0] for _ in "ab"],
                                  len(self.posts), notify.terminal_notice.call_count), (False, ["needs you"] * 2, 7, 7))
        # Unaccepted replies, unrelated answers, pending retries and done cards stay untouched.
        self.assertEqual((notify.answered(SEAT, asked, replies=ids), notify.answered(SEAT, self.now + 1, replies=[other]),
                          "settled_episode" in notify._card_read(SEAT)), (False, False, False))
        watch.seat_write(SEAT, unasked=None), ask("unrelated", [other])
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=[other]), "settled_episode" in notify._card_read(SEAT)), (True, False))
        self.looked("worked-on")
        self.status = "pending"
        ask("pending_q"), self.assertEqual([self.looked("queued")[0] for _ in "ab"], ["needs you"] * 2)
        pending_ev = self.card_event()
        self.assertEqual((notify.answered(SEAT, self.now + 1, replies=ids[:1]), notify._read_event(pending_ev["id"])["status"],
                          "settled_episode" in notify._card_read(SEAT)), (True, "pending", False))
        self.status, self.now = "delivered", self.now + 100000
        notify.retry_pending(log=lambda _: None)
        done_card = {"word": "done", "since": self.now, "began": self.now, "episode": pending_ev["episode"], "sent": True}
        notify._card_write(SEAT, done_card)
        self.assertEqual((notify._read_event(pending_ev["id"])["status"], notify.answered(SEAT, self.now + 1, replies=ids[1:]),
                          notify._card_read(SEAT)), ("delivered", True, done_card))


if __name__ == "__main__":
    unittest.main()
