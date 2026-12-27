"""A seat's second question, asked while its first stands unanswered, joins it: one card, one page.

A seat often asks again before the owner has come: another question, or the same one once more.
The owner is paged once for the episode, the page saying only that the seat needs them, and
reads every question in the seat, in the order asked, each once: the notice keeps them all,
joined with ` Also: `, and the card already out stays the only one.  The same question asked
again, in any case or spacing, keeps its first words and is dated anew.  One the seat took back
(`ak notify settled`) and asks again pages nothing more until the owner writes.  The program
`AK_BIN` names runs through tests/fixtures/akbin.py, before a seat of tests/fixtures/akseat.py,
paging tests/fixtures/sink.py; ticks and answers are called in process, on that same home.
"""

import json
import os
import sys
import time
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.sink import Sink

FIRST, SECOND = "Which branch?", "Should I also bump the version?"


def state(home, name):
    return json.loads((home.path / ".agentkit" / "state" / name).read_text())


def events(home, seat):
    """The outbox's events about that seat."""
    found = (json.loads(path.read_text())
             for path in (home.path / ".agentkit/state/notification-outbox").glob("*.json"))
    return [event for event in found if event.get("session") == seat]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SecondQuestion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        cls.sink = Sink(cls.home)
        cls.addClassCleanup(cls.sink.close)
        cls.enterClassContext(patch.dict(os.environ, cls.home.env, clear=True))
        global codex, notify, watch     # imported here: agentkit fixes its home as it is imported
        from agentkit import notify, watch
        from agentkit.harness import codex

    def ask(self, seat, question):
        done = self.home.ak("notify", "needs", question, "--session", seat)
        self.assertEqual(done.code, 0, done.err)

    def paged(self, seat):
        return self.sink.pages().count(f"🙋 Needs you · {seat}")

    def opened(self, seat):
        """A seat that asked FIRST and was paged for it."""
        Seat(self.home, seat)
        before = len(self.sink.requests)
        self.ask(seat, FIRST)
        self.sink.wait(before + 1)
        self.assertEqual(self.paged(seat), 1)
        return state(self.home, f"card-{seat}.json")

    def test_a_different_question_joins_the_open_one_and_pages_nothing_more(self):
        card = self.opened("fix-api")
        self.ask("fix-api", SECOND)
        notice = state(self.home, "notify-fix-api.json")
        self.assertEqual(notice["text"], f"{FIRST} Also: {SECOND}")
        self.assertEqual(notice["questions"], [FIRST, SECOND])
        self.assertEqual(list(notice["asked_at"]), [FIRST, SECOND])
        self.assertEqual(self.paged("fix-api"), 1)
        again = state(self.home, "card-fix-api.json")
        self.assertEqual((again["word"], again["episode"], again["sent"]),
                         ("needs you", card["episode"], True))
        self.assertEqual(len(events(self.home, "fix-api")), 1)

    def test_a_question_asked_again_keeps_its_words_and_place_and_is_dated_anew(self):
        self.opened("fix-web")
        self.ask("fix-web", SECOND)
        for again in (FIRST, "which   BRANCH?"):
            with self.subTest(again=again):
                dated = state(self.home, "notify-fix-web.json")["asked_at"][FIRST]
                self.ask("fix-web", again)
                notice = state(self.home, "notify-fix-web.json")
                self.assertEqual((notice["text"], notice["questions"]),
                                 (f"{FIRST} Also: {SECOND}", [FIRST, SECOND]))
                self.assertGreater(notice["asked_at"][FIRST], dated)
                self.assertEqual(self.paged("fix-web"), 1)
        self.assertEqual(len(events(self.home, "fix-web")), 1)

    def settle(self, seat):
        done = self.home.ak("notify", "settled", env={"AGENTKIT_SESSION": seat})
        self.assertEqual(done.code, 0, done.err)

    def test_one_taken_back_and_asked_again_pages_nothing_more(self):
        self.opened("fix-cli")
        self.ask("fix-cli", SECOND)
        # SECOND is remembered though FIRST alone was asked, and taken back, in between
        for again, told in ((FIRST, True), (SECOND, True), (FIRST.upper(), True), ("Which tag?", False)):
            with self.subTest(again=again):
                self.settle("fix-cli")
                self.ask("fix-cli", again)
                self.assertEqual(state(self.home, "card-fix-cli.json")["sent"], told)
        self.assertEqual(self.paged("fix-cli"), 1)

    def test_what_was_taken_back_is_remembered_until_the_owner_writes(self):
        self.opened("fix-docs")
        for wrote in (False, True):
            with self.subTest(wrote=wrote):
                self.settle("fix-docs")
                notify.transition("fix-docs")       # a tick sees the seat rest in between
                self.assertEqual(state(self.home, "card-fix-docs.json")["word"], "idle")
                if wrote:
                    notify.answered("fix-docs", time.time())
                self.ask("fix-docs", FIRST)
                self.assertEqual(self.paged("fix-docs"), 1 + wrote)

    def test_answering_the_one_asked_again_pages_nothing_for_the_one_beside_it(self):
        self.opened("fix-app")
        self.settle("fix-app")
        self.ask("fix-app", FIRST)
        self.ask("fix-app", SECOND)
        self.assertTrue(notify.answered("fix-app", time.time(), replies=[FIRST]))
        for later in (10, 80):
            self.assertEqual(notify.transition("fix-app", now=time.time() + later), 0)
        self.assertEqual(self.paged("fix-app"), 1)

    def test_a_terminal_told_once_is_not_told_again_while_the_channel_is_off(self):
        Seat(self.home, "fix-tty")
        with patch.object(notify, "webhook", return_value=None), \
                patch.object(notify, "terminal_notice", return_value=True) as toast:
            for _ in range(2):
                self.assertEqual(notify.main(["needs", FIRST, "--session", "fix-tty"]), 0)
                notify.transition("fix-tty", now=time.time() + 90)
                self.settle("fix-tty")
        self.assertEqual(toast.call_count, 1)
        self.assertEqual([event["status"] for event in events(self.home, "fix-tty")], ["disabled"] * 2)

    def test_a_native_question_in_another_case_is_another_question(self):
        Seat(self.home, "fix-path", model="astra", screen="codex-prompt-pane.txt")
        for call, (question, pages) in enumerate((("Use README.md?", 1), ("Use README.md?", 1),
                                                  ("Use readme.md?", 2))):
            with self.subTest(call=call):
                watch.keep("fix-path", question, question_id=codex.question_id(f"call_{call}", 0))
                watch.turn_ended("fix-path")
                with notify.session_lock("fix-path"):
                    notify.ask_kept("fix-path", ended=True)
                for later in (0, 70):
                    self.assertEqual(notify.transition("fix-path", now=time.time() + later), 0)
                self.assertEqual(self.paged("fix-path"), pages)
                self.settle("fix-path")


if __name__ == "__main__":
    unittest.main()
