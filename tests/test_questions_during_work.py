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

from fixtures.sandbox import REPO, SHM, Sandbox
from fixtures.seats import chat
from agentkit import config, history, notify, orch, record, statusbar, update, watch
from agentkit.guard import commands

SEAT = "fix-api"
FIRST = "Which schema should acme use? The parser reads both; v2 drops the legacy fields."
SECOND = "Ship v2 to acme today? The parser needs the schema first."
CARD = "🙋 Needs you · " + SEAT
FIXTURE = {"grokbuild": "grok"}     # its screen captures predate its name


class QuestionsDuringWork(Sandbox):
    def setUp(self):
        super().setUp(directory=SHM)
        config.save_session(self.cfg, SEAT, "opus", ["astra"], {"cwd": str(self.root)})
        self.posts, self.harness, self.now, self.options, self.status = [], None, 10000, {}, "disabled"

        def post(payload, files, message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status=self.status, message_id=str(len(self.posts)), webhook="sink")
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

    def carded(self, **seat):
        """The cards sent once the tick's card pass has run past a card's wait."""
        with self.clock(notify.CARD_WAIT):
            notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False, **seat})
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
        # a watcher's event hurries nobody's minute, nor where the config cannot be read
        with self.clock(1), patch.object(config, "load", side_effect=config.Error("config.toml")):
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
        self.asks(FIRST)
        self.assertEqual([len(self.carded()) for _ in range(2)], [3, 3])
        self.asks(SECOND)           # answered, it leaves the other its alert
        self.assertTrue(notify.answered(SEAT, self.now + 1, replies=[[SECOND]]))
        self.assertEqual([len(self.carded()) for _ in range(2)], [3, 3])
        with self.clock(1):
            notify.answered(SEAT, self.now)
        with self.clock(1), patch.dict(os.environ, {"AGENTKIT_SESSION": "inbox"}):
            self.assertEqual(notify.main(["needs", "--session", SEAT, FIRST]), 0)
        self.assertEqual((len(self.posts), len(self.carded())), (3, 4))
        self.asks(SECOND)
        self.assertTrue(notify.answered(SEAT, self.now, replies=[[FIRST]]))
        self.assertEqual(len(self.carded()), 5)     # one minute from the answer, even without a tick

    def test_one_told_of_is_no_news_asked_again_after_a_message_that_left_it_open(self):
        self.harness, self.status = "codex", "delivered"

        def typed(*again, after=5, tick=False):
            """The alerts by then: their owner's message put away all that was asked, and `again` was asked after it."""
            with self.clock(1):
                self.assertTrue(notify.answered(SEAT, self.now))
            at = self.now
            if tick:
                self.assertEqual(self.looked("working", self.fact("working"))[0], "working")
                with self.clock(0):
                    notify.transition(SEAT, now=self.now, seat={"name": SEAT, "attached": False})
            self.now = at + after
            for question in again:
                self.asks(question)
            with self.clock(1):     # its prompt hook is heard late
                notify.answered(SEAT, at)
            self.assertEqual(self.looked("working", self.fact("working")), ("needs you", notify.ALSO.join(again)))
            return [len(self.carded()) for _ in "abc"][-1]
        self.asks(FIRST)
        self.asks(SECOND)
        self.assertEqual(len(self.carded()), 1)
        self.assertEqual([typed(SECOND), typed(SECOND), typed(SECOND, tick=True)], [1] * 3)
        self.asks(SECOND)           # said again at its turn's end, minutes later
        self.assertEqual(len(self.carded()), 1)
        self.assertEqual(typed(SECOND, FIRST), 2)               # beside one that is news, the alert goes out for both
        self.assertTrue(notify.answered(SEAT, self.now, replies=[[SECOND]]))
        self.assertEqual(len(self.carded()), 2)
        self.asks(SECOND)
        self.assertEqual((len(self.carded()), typed(SECOND)), (2, 3))       # open at the message, but no alert told of it
        with self.clock(1):
            notify.answered(SEAT, self.now)
        self.asks(SECOND)           # told of, answered by itself and asked once more, all within the minute
        with self.clock(1):
            self.assertTrue(notify.answered(SEAT, self.now, replies=[[SECOND]]))
        self.asks(SECOND)
        self.assertEqual(len(self.carded()), 4)
        self.assertEqual(typed(SECOND, after=70), 5)            # not at once: a question of its own
        self.assertEqual(typed(FIRST, SECOND), 6)               # one beside it that no alert told of
        self.assertEqual(typed("Which schema for acme?"), 7)    # nor in the same words
        self.asks()                 # taken back and asked again
        self.asks("Which schema for acme?")
        self.assertEqual((len(self.carded()), typed("Which schema for acme?")), (8, 8))
        config._write_json(watch.state_path(), {"gh_out": {"at": self.now}})
        self.assertEqual(len(self.carded()), 8)                 # as beside any question they were told of
        with self.clock(1):
            notify.answered(SEAT, self.now)
        self.asks("Which schema for acme?")
        self.assertEqual(len(self.carded()), 9)                 # a login to renew is no question
        config._write_json(watch.state_path(), {})
        self.assertEqual(typed(FIRST, SECOND), 10)
        with self.clock(1), self.sees("working", self.fact("working")):
            self.assertEqual(notify.main(["settled", FIRST]), 0)
        self.asks(FIRST)            # taken back, and asked anew beside the other, whose alert stands
        self.assertEqual((len(self.carded()), typed(FIRST, SECOND)), (10, 11))
        self.assertEqual(typed(FIRST, SECOND), 11)
        self.asks(SECOND)           # the one that joined stands as told of too, said again minutes later
        self.assertEqual(typed(SECOND), 11)
        message = self.now + 0.5
        self.asks("Which port?")    # asked before that message is read, which leaves it alone
        with self.clock(1), self.sees("working", self.fact("working")):
            self.assertTrue(notify.answered(SEAT, self.now, typed=message))
            self.assertEqual(notify.main(["settled", "Which port?"]), 0)
        self.asks(SECOND)
        self.assertEqual(len(self.carded()), 11)
        self.status = "disabled"
        self.assertEqual([typed("Which schema for acme?") for _ in "ab"], [12, 13])      # nobody was told
        self.assertEqual(notify.terminal_notice.call_count, 13)

    def test_one_taken_back_or_answered_and_asked_anew_alerts_once_its_partner_ends(self):
        def settle(question, step=1):
            with self.clock(step), self.sees("working", self.fact("working")):
                self.assertEqual(notify.main(["settled", question]), 0)

        def answer(question, step=1):
            with self.clock(step):
                self.assertTrue(notify.answered(SEAT, self.now, replies=[[question]]))

        for status, end_first, end_second, same_clock in (
                ("delivered", settle, settle, False), ("delivered", settle, answer, False),
                ("delivered", answer, settle, False), ("delivered", answer, answer, False),
                ("disabled", settle, settle, False), ("delivered", settle, settle, True)):
            with self.subTest(status=status, end_first=end_first.__name__,
                              end_second=end_second.__name__, same_clock=same_clock):
                self.setUp()
                self.harness, self.status = "codex", status
                self.asks(FIRST)
                self.asks(SECOND)
                self.assertEqual(len(self.carded()), 1)
                end_first(FIRST, 0 if same_clock else 1)
                if same_clock:
                    with self.clock(0), self.sees("working", self.fact("working")), \
                            patch.object(orch, "find", return_value={"name": SEAT}):
                        self.assertEqual(notify.main(["needs", FIRST]), 0)
                else:
                    self.asks(FIRST)
                self.assertEqual(len(self.carded()), 1)
                end_second(SECOND)
                self.assertEqual([len(self.carded()) for _ in "ab"], [2, 2])
                # Merely repeating a standing question keeps its alert once its partner ends.
                self.asks(SECOND)
                self.asks(FIRST)
                end_second(SECOND)
                self.assertEqual(len(self.carded()), 2)
        # A pending shared alert is retired once every question it covered has ended.
        self.setUp()
        self.harness, self.status = "codex", "pending"
        self.asks(FIRST)
        self.asks(SECOND)
        self.assertEqual(len(self.carded()), 1)
        first_event = notify._card_key(notify._card_read(SEAT)["episode"])
        settle(FIRST)
        self.asks(FIRST)
        settle(SECOND)
        self.assertEqual(notify._read_event(first_event)["status"], "disabled")
        self.status = "delivered"
        self.assertEqual([len(self.carded()) for _ in "ab"], [2, 2])

    def test_one_asked_from_outside_waits_its_minute_too(self):
        for harness, legacy, alerts in (("codex", False, [0, 1, 1]), ("codex", True, [0, 1, 1]),
                                        (None, False, [1, 1, 1])):      # no seat: no later look would send it
            with self.subTest(harness=harness, legacy=legacy):
                self.setUp()
                self.harness = harness
                with self.clock(1), patch.dict(os.environ, {"AGENTKIT_SESSION": "inbox"}):
                    self.assertEqual(notify.main(["needs", "--session", SEAT, FIRST]), 0)
                self.assertEqual([len(self.posts), *(len(self.carded(legacy=legacy)) for _ in "ab")], alerts)

    def test_one_taken_back_leaves_the_others_their_dates_and_alert(self):
        """`+` asks, `=` keeps a dialog's back for the turn's end, `-` takes back, `~` as `d` is asked that moment; a
        number is as long a wait, then the card pass, `?` a minute and that pass while Discord takes
        nothing, `s` the turn's end; `!` damages the card."""
        says = {"a": FIRST, "b": SECOND, "c": "Ship v2 to whom?", "d": "Which schema should acme use?", "e": "Ship v3? Also: to whom?"}
        self.harness, answered = "claude", notify.answered

        def dates():        # of each still asked
            notice, kept = notify.last(SEAT) or {}, watch.questions_kept(watch.seat_read(SEAT).get("unasked"))
            return {q: ([(notice.get(field) or {}).get(notify.question_key(q)) for field in ("asked_at", "question_times")],
                        [k["at"] for k in kept if k["text"] == q]) for q in watch.questions.pending(SEAT)}

        def back(q):
            was = dates()
            with patch.object(watch, "forget", side_effect=AssertionError("it takes the state lock, under the notice's")):
                notify.main(["settled", *filter(None, [q])])
            self.assertLessEqual(dates().items(), was.items())

        def meanwhile(q):
            with patch.object(notify, "answered", lambda *a, **k: (watch.keep(SEAT, says["d"]), answered(*a, **k))):
                notify.main(["settled", q])

        def down(_q):
            with self.clock(60), patch.object(notify, "post", side_effect=lambda *a: a[-1].update(status="pending", error="down") or 1):
                notify.transition(SEAT)
        does = {"+": lambda q: notify.main(["needs", q]), "=": lambda q: watch.keep(SEAT, q), "-": back, "~": meanwhile, "?": down,
                "s": lambda _q: self.looked("prompt", self.fact("at_prompt")), "!": lambda _q: config.card_path(SEAT).write_text("{")}
        for alerts, asked, steps in (      # the alerts so far, and what is asked still
                (1, "cb", "+a +c -a =b 60"), (1, "cb", "stop 60"), (1, "b", "-c 60"), (1, "ba", "+a"), (2, "a", "+d -b -d 60"),
                (4, "b", "- +a =b 60 -a stop 60"), (4, "", "-"),
                (4, "c", "+a 50 -a +c 50"), (5, "bc", "- +b +c 60"), (5, "c", "+c -b 60 60"), (7, "d", "- +a 60 60 +d -a 60"), (7, "a", "+a -d"),
                (8, "e", "- +c +e 60 +e -c 60 60"), (8, "b", "- +a ? +b -a"), (9, "b", "60"), (9, "bd", "=a ~a"), (9, "", "- =b ! -b")):
            for step in steps.split():
                with self.clock(int(step) if step.isdigit() else 1), self.sees("working", self.fact("working")), patch.object(orch, "find", return_value={"name": SEAT}):
                    does.get(step[0], lambda _q: notify.transition(SEAT))(says.get(step[-1]))
            self.assertEqual((len(self.posts), watch.questions.pending(SEAT)), (alerts, [says[each] for each in asked]), steps)
            self.assertNotIn('"pending"', "".join(f.read_text() for f in notify.outbox().glob("*.json")), steps)
            self.assertRaises(config.Error, notify.main, ["settled", ""])
            for words in ("--session", "Who", "Ship v2", "ship v2 to whom?") if {*asked} > {"c"} else ("Who",):
                with self.assertRaises(config.Error) as refused:
                    notify.main(["settled", words])
                for each in asked:
                    self.assertIn(says[each], str(refused.exception))
        watch.keep(SEAT, FIRST)
        watch.keep(SEAT, SECOND)
        with self.assertRaises(config.Error):
            notify.main(["settled", "Which schema"])
        self.assertEqual(watch.questions.pending(SEAT), [FIRST, SECOND])
        config.card_path(SEAT).unlink()
        back("Which schema")
        self.assertEqual(watch.questions.pending(SEAT), [SECOND])
        self.assertNotIn("answered", [kind for _, kind, _ in history.owner(0, 1e12)])       # by nobody

    def test_a_dialog_after_an_answered_one_has_its_own_minute(self):
        for harness, older in [(name, older) for name, _ in config.manifests() for older in (False, True)]:
            self.setUp()
            self.harness = harness
            with self.subTest(harness=harness, older=older):
                if older:           # asked before both dialogs, and open still
                    self.asks(FIRST)
                for after in 0, 45:
                    self.now += after
                    self.looked("working", self.fact("working"))        # the first was answered, and a look saw the turn go on
                    self.assertEqual(self.looked("dialog", self.fact("asking") or self.fact("working"))[0], "needs you")
                    with self.clock(5):
                        notify.transition(SEAT)
                    self.assertEqual(len(self.posts), int(older and after > 0))
                if not older:       # one asked beside it takes nothing off its minute
                    self.asks(SECOND)
                self.assertEqual(len(self.posts), int(older))
                self.assertEqual(self.carded(), [CARD])
        # a standing question keeps its minute if its seat exits and reopens while a run or wait goes on
        for harness, flag, card_while_gone in (("claude", "exited", True), ("codex", "resumable", False), ("claude", "restart", True)):
            with self.subTest(harness=harness, flag=flag, card_while_gone=card_while_gone):
                self.setUp()
                self.harness, live = harness, {"name": SEAT, "attached": False}
                (config.RUNS / "acme-parser").mkdir(parents=True)
                record.save_state(config.RUNS / "acme-parser", {"run_id": "acme-parser", "state": "running",
                                                                "launched_session": SEAT, "started_at": self.now, "finished_at": None})
                self.asks(FIRST)
                asked = self.now
                with self.clock(10), patch.object(orch, "open_seat", return_value=None):
                    self.assertEqual(watch.announce_state({**live, flag: True}, cfg=self.cfg, look=True,
                                                          auth_out={}, gh_out={}, token_out={})["word"], "working")
                    if card_while_gone:
                        notify.transition(SEAT, now=self.now, seat={**live, flag: True})
                self.assertEqual(self.looked("prompt", self.fact("at_prompt")), ("needs you", FIRST))
                self.now = asked
                self.assertEqual(self.carded(), [CARD])

    def test_a_dialog_s_minute_is_its_own_whatever_saw_it_first_or_was_cut_short(self):
        for case in ("same", "next", "paused", "card only", "cut short", "cut short, then answered"):
            with self.subTest(case=case):
                self.setUp()
                self.harness, seat = "claude", {"name": SEAT, "attached": False}
                works, asks = self.fact("working"), self.fact("asking")

                def passes():           # a card pass, before a look has told the seat's row of the dialog
                    with self.clock(1), self.sees("dialog", asks):
                        watch.look_at(seat, cfg=self.cfg)
                        notify.transition(SEAT, now=self.now, seat=seat)
                    return self.now

                if case == "card only":
                    self.assertEqual(self.looked("working", works)[0], "working")
                else:
                    config.set_seat_paused(SEAT, True)
                    self.assertEqual(self.looked("working", works)[0], "paused")
                    config.set_seat_paused(SEAT, False)
                began = passes()
                if case != "card only":
                    self.assertEqual(self.looked("dialog", asks)[0], "needs you")
                if case != "same":
                    self.now = began + 49
                    if case.startswith("cut short"):  # its alert is queued, and the pass ends before its card says so
                        with patch.object(notify, "_card_write", side_effect=OSError("cut short")):
                            self.carded()
                    if case == "cut short, then answered":
                        notify.answered(SEAT, self.now)
                    if case == "paused":
                        config.set_seat_paused(SEAT, True)
                        self.assertEqual(self.looked("working", works)[0], "paused")
                        config.set_seat_paused(SEAT, False)
                    else:
                        self.assertEqual(self.looked("working", works)[0], "working")
                        if case == "card only":
                            self.assertEqual(self.looked("working", works)[0], "working")
                    began = passes()
                    notify.retry_pending()
                self.assertEqual(self.posts, [])
                for early, posts in (1, []), (0, [CARD]):
                    self.now = began - early
                    self.assertEqual(self.carded(), posts)
                # one look that misses it is no news once its owner was told
                self.looked("working", works), self.looked("dialog", asks)
                self.assertEqual(self.carded(), [CARD])

    def test_what_is_no_question_alerts_by_its_first_minute_through_ak_s_own_tries(self):
        self.harness, began = "claude", self.now
        failed = {"reason": "its move to another account failed", "since": began}
        for wait in (failed, None, failed):
            watch.seat_write(SEAT, usage_wait=wait)
            self.assertEqual(self.looked("working", self.fact("working"))[0], "needs you" if wait else "working")
            if wait:
                notify.transition(SEAT, now=self.now)
        watch.keep(SEAT, FIRST), watch.keep(SEAT, SECOND)
        with self.clock(40), patch.object(notify.time, "time", return_value=self.now):
            notify.main(["settled", FIRST])
        self.now = began
        self.assertEqual(self.carded(), [CARD])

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
