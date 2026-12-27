"""A standing question stays `needs you` through a turn a run's result opens.

A seat asks and works on: `needs you`, with its text, and one alert after `CARD_WAIT`.  A
run's result opens a turn: the seat keeps `needs you`, its alert still goes out during that
turn, the bar's second line says the question, and a newer question it asks then waits beside
the first for its answer.  The stop reads `needs you` with both, though a run of its own
goes on, and neither a second such turn nor its stop pages again; a blocking card the harness
draws meanwhile pauses the seat at once.  Every registered harness, through the look, the
ladder and the card pass, its hooks' facts and its screens its own fixtures; a sandbox HOME, a
fixed clock, tmux and Discord faked.
"""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox
from fixtures.seats import chat
from agentkit import config, notify, orch, record, statusbar, update, watch
from agentkit.guard import commands

SEAT = "fix-api"
FIRST = "Which schema should acme use? The parser reads both; v2 drops the legacy fields."
SECOND = "Ship v2 to acme today? The parser needs the schema first."
CARD = "🙋 Needs you · " + SEAT
FIXTURE = {"grokbuild": "grok"}     # its screen captures predate its name


class QuestionsDuringWork(Sandbox):
    def setUp(self):
        super().setUp()
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.posts, self.harness, self.now, self.options = [], None, 10000, {}

        def post(payload, files, message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status="disabled", message_id=str(len(self.posts)), webhook="sink")
            return 0

        def tmux(*args, **_kw):
            for command in commands(args):
                if command[0] == "set-option" and "-t" in command:
                    self.options[command[command.index("-t") + 2]] = command[-1]
            return 0, ""

        self.stack.enter_context(patch.dict(os.environ, {
            "AGENTKIT_SESSION": SEAT, "AGENTKIT_DISCORD_WEBHOOK": "off", "AK_NOTIFY_SINK": "off",
            "AK_RUN_ROLE": ""}))
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=tmux))
        self.stack.enter_context(patch.object(orch, "listing", return_value=[
            {"name": SEAT, "attached": False}]))
        self.stack.enter_context(patch.object(
            orch, "find", return_value={"name": SEAT, "attached": False}))
        self.stack.enter_context(patch.object(
            watch, "seat_model", side_effect=lambda *_a, **_k: (self.harness, "acme")))
        # each stop's closing message says its questions, as a seat's must for them to stand
        self.stack.enter_context(patch.object(notify, "conversation_of",
                                              chat(lambda: FIRST + "\n" + SECOND)))

    def fact(self, state, mark=None):
        """What the harness's own hooks write down for `state`: the event its manifest marks
        `mark`, else one with no kinds, a blocking card's being the first; {} where none does."""
        for event in (config.manifest(self.harness).get("hooks") or {}).get("event") or ():
            kinds = event.get("kinds") or [""]
            if event.get("state") == state and (event.get(mark) if mark
                                                else state == "asking" or kinds == [""]):
                return {"session": SEAT, "event": event["name"], "kind": kinds[0], "text": "",
                        "at": self.now}
        return {}

    def clock(self, after):
        self.now += after
        return patch.object(watch.time, "time", return_value=self.now)

    def asks(self, question):
        """The seat's own `ak notify needs`, during a turn."""
        with self.clock(1):
            self.assertEqual(notify.main(["needs", question]), 0)

    def looked(self, screen, fact):
        """The seat as every screen reads it after a fresh look: its word and reason."""
        pane = (REPO / "tests/fixtures" /
                f"{FIXTURE.get(self.harness, self.harness)}-{screen}-pane.txt").read_text()
        with self.clock(10), patch.object(watch, "hook_facts", return_value=fact), \
                patch.object(watch, "pane_text", return_value=pane):
            answer = watch.announce_state({"name": SEAT, "attached": False}, cfg=self.cfg,
                                          look=True, auth_out={}, gh_out={}, token_out={})
        return answer["word"], answer["reason"]

    def carded(self):
        """The cards sent once the tick's card pass has run past a card's wait."""
        with self.clock(notify.CARD_WAIT):
            notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False})
        return self.posts

    # Every harness keeps its native question cards; a standing question stays `needs you`
    # through independent work, "as long as there's a question that can be answered", and an
    # automatic update never resolves it. [15 Dec 2026]
    def test_every_harness_keeps_needs_you_through_independent_work(self):
        for harness, _manifest in config.manifests():
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.asks(FIRST)
                self.assertEqual(self.looked("working", self.fact("working"))[0], "needs you")
                self.assertEqual(self.looked("prompt", self.fact("at_prompt")),
                                 ("needs you", FIRST))
                self.assertEqual(self.carded(), [CARD])
                # a run of its own goes on, and its result opens a turn while FIRST stands
                (config.RUNS / "acme-parser").mkdir(parents=True)
                record.save_state(config.RUNS / "acme-parser", {
                    "run_id": "acme-parser", "state": "running", "launched_session": SEAT,
                    "started_at": self.now, "finished_at": None})
                self.assertEqual(self.looked("working", self.fact("working")),
                                 ("needs you", FIRST))
                self.asks(SECOND)
                self.assertEqual(self.looked("working", self.fact("working")),
                                 ("needs you", FIRST + " Also: " + SECOND))
                self.assertEqual(self.carded(), [CARD])
                # a blocking card is a pause, at once; its turn then runs on with FIRST standing
                self.assertEqual(self.looked("dialog", self.fact("asking"))[0], "needs you")
                self.assertEqual(self.looked("working", self.fact("working")),
                                 ("needs you", FIRST + " Also: " + SECOND))
                # its stop asks both, on background work as on none, and pages nobody again
                stop = self.fact("working", "background") or self.fact("at_prompt")
                self.assertEqual(self.looked("prompt", stop),
                                 ("needs you", FIRST + " Also: " + SECOND))
                self.assertEqual(self.carded(), [CARD])
                self.assertIsNone(watch.seat_read(SEAT).get("unasked"))

    def test_a_turn_a_runs_result_opens_keeps_needs_you(self):
        for harness, _manifest in config.manifests():
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.asks(FIRST)
                self.assertEqual(self.looked("working", self.fact("working"))[0], "needs you")
                self.assertEqual(self.looked("prompt", self.fact("at_prompt")),
                                 ("needs you", FIRST))
                self.assertNotIn(FIRST, self.options[statusbar.WHY])
                notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False})
                self.assertEqual(self.posts, [])
                # a run's result opens a turn before the alert is out
                self.assertEqual(self.looked("working", self.fact("working")),
                                 ("needs you", FIRST))
                self.assertIn(FIRST, self.options[statusbar.WHY])
                state = watch.session_state(SEAT, now=self.now,
                                            session={"name": SEAT, "attached": False}, cfg=self.cfg)
                self.assertIs(state.get("question"), True)
                self.assertEqual(self.carded(), [CARD])
                # its stop and a second such turn page nobody again; his reply ends it
                self.assertEqual(self.looked("prompt", self.fact("at_prompt")),
                                 ("needs you", FIRST))
                self.assertNotIn(FIRST, self.options[statusbar.WHY])
                self.assertEqual(self.carded(), [CARD])
                self.assertEqual(self.looked("working", self.fact("working")),
                                 ("needs you", FIRST))
                self.assertEqual(self.carded(), [CARD])
                self.assertEqual(self.looked("prompt", self.fact("at_prompt")),
                                 ("needs you", FIRST))
                self.assertEqual(self.carded(), [CARD])
                if bg := self.fact("working", "background"):
                    self.assertEqual(self.looked("prompt", bg), ("needs you", FIRST))
                    self.assertNotIn(FIRST, self.options[statusbar.WHY])
                    # a turn woken while Stop/background stays the last fact (e.g. no user message)
                    woke = SimpleNamespace(name="fake", reads_messages=False, names_answered=False,
                                           user_messages=lambda *_a, **_k: [],
                                           answers=lambda *_a: [], read_by=lambda *_a: None,
                                           said=lambda *_a: [{"who": "model", "text": FIRST},
                                                             {"who": "model", "text": "Reading."}])
                    with patch.object(notify, "conversation_of",
                                      lambda *_a, **_k: (woke, {}, None, "conv")):
                        self.assertEqual(self.looked("working", bg), ("needs you", FIRST))
                        self.assertIn(FIRST, self.options[statusbar.WHY])
                        self.assertEqual(update.working_sessions(cfg=self.cfg), [SEAT])
                notify.answered(SEAT, self.now + 1)
                self.assertEqual(self.looked("working", self.fact("working"))[0], "working")

    def delivered(self, payload, files, message, receipt):
        self.posts.append(payload["content"])
        receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
        return 0

    def test_a_failed_seat_lookup_still_gives_its_question_a_minute(self):
        self.harness = "claude"
        self.looked("working", self.fact("working"))
        with patch.object(orch, "find", side_effect=[None, {"name": SEAT, "attached": False}]):
            self.asks(FIRST)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.carded(), [CARD])

    def test_a_question_taken_back_leaves_the_bar_and_asked_again_sends_no_second_alert(self):
        notify.post.side_effect = self.delivered
        self.harness = "claude"
        self.looked("working", self.fact("working"))
        self.asks(FIRST)
        self.assertEqual(self.carded(), [CARD])
        with self.clock(5):
            self.assertEqual(notify.main(["settled"]), 0)
        self.assertEqual(watch.seat_read(SEAT)["word"], "working")
        self.assertNotIn(FIRST, self.options[statusbar.WHY])
        again = FIRST.replace("Which", "WHICH")     # a plain question is the same in any case
        self.asks(again)
        self.assertEqual(self.looked("working", self.fact("working")), ("needs you", again))
        self.assertEqual(self.carded(), [CARD])
        self.assertEqual(self.looked("prompt", self.fact("at_prompt")), ("needs you", again))
        self.assertEqual(self.carded(), [CARD])
        # another beside it is news, after its own minute; so is the first once he answered it
        self.asks(SECOND)
        self.assertEqual(self.posts, [CARD])
        self.assertEqual(self.carded(), [CARD] * 2)
        notify.answered(SEAT, self.now + 1)
        self.now += 2
        self.asks(FIRST)
        self.carded()
        self.assertEqual(self.carded(), [CARD] * 3)

    def test_a_watchers_event_leaves_the_questions_minute(self):
        self.harness = "claude"
        self.looked("working", self.fact("working"))
        self.asks(FIRST)
        with self.clock(5):
            self.assertEqual(notify.shaped("needs", "Claude needs login", session=SEAT,
                                           event_id="auth:fix-api:claude:10016"), 0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.carded(), [CARD])

    def test_a_question_taken_back_is_shown_once_on_his_terminal_and_reaches_his_channel(self):
        def refused(payload, files, message, receipt):
            receipt.update(status="pending", error="HTTP 503")
            return 0
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.setUp()
                self.harness = "claude"
                notify.terminal_notice.return_value = True
                notify.post.side_effect = refused
                self.looked("working", self.fact("working"))
                self.asks(FIRST)
                with patch.object(notify.channels, "settings", return_value={"needs": enabled}):
                    self.carded()
                self.assertEqual(notify.terminal_notice.call_count, int(enabled))
                with self.clock(5):
                    self.assertEqual(notify.main(["settled"]), 0)
                notify.post.side_effect = self.delivered
                self.asks(FIRST)
                self.carded()
                self.assertEqual(self.carded(), [CARD])
                self.assertEqual(notify.terminal_notice.call_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
