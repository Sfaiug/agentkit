"""A standing question stays `needs you` through a turn a run's result opens.

A seat stops on a question: `needs you`, with its text, and one alert after `CARD_WAIT`.  A
run's result opens a turn: the seat keeps `needs you`, its alert still goes out during that
turn, the bar's second line says the question, and a newer question it asks then waits beside
the first for his answer.  The stop reads `needs you` with both, though a run of its own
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
            watch, "seat_model", side_effect=lambda *_a, **_k: (self.harness, "acme")))
        self.stack.enter_context(patch.object(notify, "conversation_of", chat(lambda: "Built.")))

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

    def asks(self, *question):
        with self.clock(1), self.sees("working", self.fact("working")), \
                patch.object(orch, "find", return_value={"name": SEAT}):
            self.assertEqual(notify.main(["needs", *question] if question else ["settled"]), 0)
        self.assertEqual("needs you" in self.options.pop(statusbar.TOP), bool(question))

    def sees(self, screen, fact):
        pane = (REPO / "tests/fixtures" /
                f"{FIXTURE.get(self.harness, self.harness)}-{screen}-pane.txt").read_text()
        return patch.multiple(watch, hook_facts=lambda *_a, **_k: fact, pane_text=lambda *_a, **_k: pane)

    def looked(self, screen, fact):
        """The seat as every screen reads it after a fresh look: its word and reason."""
        with self.clock(10), self.sees(screen, fact):
            answer = watch.announce_state({"name": SEAT, "attached": False}, cfg=self.cfg,
                                          look=True, auth_out={}, gh_out={}, token_out={})
        return answer["word"], answer["reason"]

    def carded(self):
        """The cards sent once the tick's card pass has run past a card's wait."""
        with self.clock(notify.CARD_WAIT):
            notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False})
        return self.posts

    # Every harness keeps its native question cards; a question asked mid-turn is `needs you` "as
    # long as there's a question that can be answered", through independent work too, and an
    # automatic update never resolves it. [15 Dec 2026]
    def test_every_harness_keeps_needs_you_through_independent_work(self):
        for harness, _manifest in config.manifests():
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.asks(FIRST)
                self.assertIn(FIRST, self.options[statusbar.WHY])
                self.assertEqual(self.looked("working", self.fact("working")), ("needs you", FIRST))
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
                self.asks()

    def test_an_alert_stands_for_each_question_it_names(self):
        self.harness = "codex"
        self.asks(FIRST)
        with self.clock(1):         # a watcher's event hurries nobody's minute
            notify.shaped("needs", "Log in to acme", session=SEAT, event_id="auth:fix-api:1")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.carded(), [CARD])
        typed = self.now + 1
        self.asks(SECOND)
        self.asks(SECOND.upper())   # said again, it is the same question
        self.assertEqual(self.carded(), [CARD])
        with self.clock(1):
            self.assertTrue(notify.answered(SEAT, self.now, typed=typed + 0.5))
        self.assertEqual(notify.last(SEAT)["text"], SECOND)
        self.asks(FIRST)            # asked again before a tick, it is not the one alerted
        self.assertEqual([len(self.carded()) for _ in range(2)], [2, 2])
        self.asks()                 # taken back, and the next one is new
        self.asks("Once more: " + FIRST)
        self.assertEqual([len(self.carded()) for _ in range(2)], [3, 3])
        self.asks(SECOND)           # answered, it leaves the other its alert
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=[[SECOND]]))
        self.assertEqual([len(self.carded()) for _ in range(2)], [3, 3])
        with self.clock(1):
            notify.answered(SEAT, self.now)
        with self.clock(1), patch.dict(os.environ, {"AGENTKIT_SESSION": "inbox"}):
            self.assertEqual(notify.main(["needs", "--session", SEAT, FIRST]), 0)
        self.assertEqual(len(self.posts), 4)
        self.asks(SECOND)
        self.assertTrue(notify.answered(SEAT, self.now, replies=[[FIRST]]))
        self.assertEqual(len(self.carded()), 5)     # one minute from the answer, even without a tick

    def test_one_taken_back_and_asked_again_goes_on_with_its_alert(self):
        self.harness, said, keys = "codex", [], [0]
        self.asks(FIRST), self.carded()
        with patch.object(notify, "owner_messages", side_effect=lambda *_a, **_k: list(said)), \
                patch.object(notify, "_last_input", side_effect=lambda *_a: keys[-1]):
            for alerts, case in ((1, ""), (1, ""), (2, "they wrote"), (3, "they opened it"), (5, "it was done"), (6, "never out"), (7, "an hour on"),
                                 (8, "beside another"), (8, "beside another"), (9, "they wrote"), (10, "after another's")):
                "never" in case and notify._write_event({**notify._read_event(notify._card_key(notify._card_read(SEAT)["episode"])), "status": "pending"})
                self.asks()
                "after" in case and [self.asks(SECOND), self.carded(), self.asks()]
                "done" in case and [self.carded(), notify._send_card(SEAT, "done", notify._card_read(SEAT), {"reason": ""}, "v2")]
                self.now += 3600 if "hour" in case else 1
                said.extend([{"at": self.now, "text": "Wait."}] * ("wrote" in case)), keys.extend([self.now] * ("opened" in case))
                self.asks(FIRST), "beside" in case and self.asks(SECOND)
                self.carded(), self.clock(3600), self.carded()
                self.assertEqual((len(self.carded()), notify.terminal_notice.call_count), (alerts, alerts), case)

    def test_a_dialog_s_alert_stands_for_its_question_and_no_other(self):
        for beside, alerts in ((False, [1, 1, 1]), (True, [1, 1, 2])):
            with self.subTest(beside=beside):
                self.setUp()
                self.harness = "claude"
                if beside:
                    self.asks(SECOND)
                    self.assertEqual(self.looked("limit-menu", self.fact("working")), ("needs you", SECOND))
                with self.clock(1):
                    self.assertTrue(watch.keep(SEAT, FIRST))
                self.assertNotEqual(self.looked("dialog", self.fact("asking"))[1], SECOND)
                sent = [len(self.carded())]
                if beside:          # answered, and the turn runs on
                    self.assertTrue(notify.answered(SEAT, self.now, replies=[[FIRST, "v2"]]))
                    self.assertEqual(self.looked("working", self.fact("working")), ("needs you", SECOND))
                else:               # put away: its turn's end asks it again, as the seat does itself
                    self.assertEqual(self.looked("prompt", self.fact("at_prompt")), ("needs you", FIRST))
                    self.asks(FIRST)
                self.assertEqual(sent + [len(self.carded()) for _ in range(2)], alerts)

    def test_a_turn_a_runs_result_opens_keeps_needs_you(self):
        for harness, _manifest in config.manifests():
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.asks(FIRST)
                self.assertEqual(self.looked("working", self.fact("working")), ("needs you", FIRST))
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
