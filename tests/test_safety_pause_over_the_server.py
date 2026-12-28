"""With "Continue after safety pause" on, health resumes the main conversation through its
server regardless of the screen. Only a launch whose server takes no line is typed into."""
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock, patch

import test_seat_error_record as seats
from agentkit import config, harness, orch, watch
from agentkit.harness import codex


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Health(n) for n in vars(Health) if n.startswith("test_"))


class Health(seats.SeatErrorRecord):
    def setUp(self):
        super().setUp()
        self.answer, self.tries = "accepted", []
        self.enterContext(patch.object(harness.Harness, "continue_main", self.continue_main))
        self.state = watch.load_state()
        self.switch, self.meanwhile = config.HOME / config.CONFIG_NAME, bool
        self.taken = bool       # what an accepted try does at once: queued only, nothing
        self.switch.write_text("continue_safety_pause = true\n")

    def continue_main(self, name, expected, line, message_id, allow, deadline=None, beside=False, **_kw):
        self.tries.append((name, line))     # asked at all, whatever `allow` then says
        self.beside = beside
        self.meanwhile()
        sent = self.answer if allow() else "unsent"
        if sent == "accepted":
            self.taken()
        return sent

    def refused(self, kind="cyber_policy"):
        """The entries of a turn refused now."""
        stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        return [{**entry, "timestamp": stamp} for entry in seats.failed("codex", kind, None, "Declined.")]

    def seat_refused(self, **kind):
        self.name = self.record("codex", self.refused(**kind), "› half a line")
        self.rollout, = self.root.glob(f"rollout-*{self.seats:02d}.jsonl")

    def records(self, *entries):
        with self.rollout.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in entries)

    def refuse_again(self):
        self.records(*self.refused())

    def look(self, after=0, cfg={"continue_safety_pause": True}, dry=False):
        """How many tries one look makes, `after` seconds on."""
        self.now, before = self.now + after, len(self.tries)
        watch.health(cfg, self.state, dry, self.lines.append)
        return len(self.tries) - before

    def test_it_goes_on_through_its_server_and_nothing_is_typed(self):
        self.seat_refused()
        self.assertEqual([self.look(), self.look(60)], [1, 0])
        self.assertEqual((self.tries, self.beside), ([(self.name, watch.SAFETY_LINE)], False))
        self.refuse_again()
        self.assertEqual([self.look(60), self.look(60), self.look(60)], [0, 1, 0])
        self.answer = "uncertain"       # it may have been taken: it counts too
        self.assertEqual([self.look(120), self.look(60)], [1, 0])
        self.look(watch.GIVE_UP)
        self.assertTrue(self.state["stalls"][self.name]["told"])
        self.assertEqual(self.look(watch.GIVE_UP), 1)
        self.assertEqual(self.typed, [])
        self.assertEqual(sum(self.name in line and "through its own server" in line
                             for line in self.lines), len(self.tries))

    def test_its_owner_is_asked_until_its_record_ends_on_a_refusal_no_more(self, shaped=watch.notify.shaped):
        def asked(after):
            self.look(after)
            return (watch.notify.last(self.name) or {"text": ""})["text"]

        def continued():        # Codex 0.180.0 has the try's turn on record as it confirms it
            self.answer, self.pane = "accepted", ""
            self.taken = lambda: self.records(seats.started("turn-2"))

        def unsaved():      # stopped before it saved that its owner was asked
            self.state["stalls"][self.name].pop("told")
            overloaded()

        def parted():       # as by a rename in a look
            self.state["stalls"].pop(self.name)
            self.records(*seats.answered("codex", "Done."))

        def unwritten():    # only its row still says so, behind a blank screen
            parted()
            watch.notify.clear(self.name)
            self.pane = ""

        def paused():
            self.records(*seats.answered("codex", "Done."))
            config.set_seat_paused(self.name, True)

        def exited():
            self.records(*seats.answered("codex", "Done."))
            self.seat["exited"] = True

        self.enterContext(patch.object(watch.notify, "shaped", shaped))
        self.enterContext(patch.object(watch, "sync_title"))
        self.enterContext(patch.object(watch.usage, "collect", return_value={
            "openai": {"provider": "openai", "meters": []}}))
        limited = {"response_too_many_failed_attempts": {"http_status_code": 429}}
        overloaded = lambda: self.records(*self.refused(kind="server_overloaded"))
        self.answer = "unsent"
        self.seat_refused()
        self.assertEqual(asked(0), "")
        self.assertIn("check's refusal", asked(watch.GIVE_UP))
        self.records(*seats.answered("codex", "Which port?"))
        watch.notify.record(self.name, "needs", "Which port?")      # its own, in that one's place
        self.assertEqual((asked(60), self.state["stalls"]), ("Which port?", {}))
        for goes_on in continued, overloaded, unsaved, parted, unwritten, paused, lambda: self.records(
                *seats.failed("codex", limited, None, "exceeded retry limit, last status: 429 Too Many Requests")), exited:
            self.answer = "unsent"
            self.seat_refused()
            self.pane = quiet = "› Ask Codex\n  Astra high · /acme"
            self.assertEqual(asked(0), "")
            self.assertIn("check's refusal", asked(watch.GIVE_UP))
            with patch.object(harness.Harness, "error", side_effect=OSError):   # not to be read now
                self.assertTrue(asked(60))
            self.assertIn("check's refusal", asked(60))
            goes_on()
            self.assertEqual(asked(60), "")
            self.assertNotIn("refusal", watch.seat_read(self.name)["reason"])   # its row
            self.seat.pop("exited", None)
            config.set_seat_paused(self.name, False)
            self.pane = quiet
            overloaded()
            self.assertEqual([asked(60), asked(watch.STALL_WAIT), self.typed], ["", "", ["continue"]])
            for after in watch.GIVE_UP, 60:     # any other error: until the seat is opened
                self.assertIn("stalled on Declined", asked(after))

    def row(self, after):
        """Its row as anything draws it once that look has ended."""
        self.look(after)
        return watch.session_state(self.name)["word"]

    def hook(self, event="UserPromptSubmit"):
        config.record_hook_fact(self.name, {"event": event, "at": config.heard_at(self.name)})

    def test_once_asked_about_a_refusal_it_needs_its_owner(self, shaped=watch.notify.shaped):
        self.enterContext(patch.object(watch.notify, "shaped", shaped))
        self.answer = "unsent"
        for kind, asked in ("cyber_policy", "needs you"), ("server_overloaded", "working"):
            self.seat_refused(kind=kind)
            self.hook()
            self.assertEqual([self.row(0), self.row(watch.GIVE_UP), self.row(60)], ["working", asked, asked])
            self.assertIn("for an hour", watch.notify.last(self.name)["text"])
            self.records(seats.started("turn-2"))       # its goal's, which runs no hook as it begins
            self.assertEqual(self.row(60), "working")

    def test_it_is_asked_once_while_they_only_look_in_and_later_turns_are_refused(self, shaped=watch.notify.shaped):
        def looked_into():
            orch.seen_by_user(self.name, self.seat)

        def tried():        # ak's next try: its line's hook looks, and the cards are read, as it runs
            self.records(seats.started("turn-2"))
            self.hook()
            self.assertEqual(watch.announce_state(self.seat, look=True)["word"], "working")
            episode()
            self.refuse_again()
            self.pane = "■ Declined twice.\n› half a line"

        def went_on():      # a line's turn ends well, then its goal's, which runs no hook, is refused
            self.hook()
            self.hook("Stop")
            self.records(*seats.answered("codex", "Noted."))
            self.refuse_again()

        def episode():      # one card goes out for each
            watch.notify.transition(self.name, seat=self.seat)
            return watch.notify._card_read(self.name)["episode"]

        self.enterContext(patch.multiple(watch.notify, shaped=shaped, _send_card=Mock(return_value=0)))
        self.answer = "unsent"
        self.seat_refused()
        self.pane = "■ Declined.\n› half a line"
        self.hook()
        self.assertEqual([self.row(0), self.row(watch.GIVE_UP)], ["working", "needs you"])
        asked, card = watch.notify.last(self.name), episode()
        for later in looked_into, tried, went_on:
            with self.subTest(later=later.__name__):
                later()
                self.assertEqual([watch.notify.last(self.name), self.row(60), self.row(60), episode()],
                                 [asked, "needs you", "needs you", card])
        self.records(*seats.answered("codex", "Done."))
        self.hook("Stop")
        self.assertEqual((self.row(60), watch.notify.last(self.name)), ("idle", None))

    def test_a_goal_a_refusal_left_blocked_goes_on_after_the_turn_of_a_line(self):
        refused, turns, client = self.now, self.refused(), Mock()
        # Lines went in as the refused turn ended: two were done within its window of two seconds.
        for after, line in ((.7, seats.answered("codex", "Noted.")),
                            (.7, seats.failed("codex", "server_overloaded", None, "Busy.")),
                            (60, seats.answered("codex", "Noted."))):
            self.now += after
            turns += [{**entry, "timestamp": self.refused()[0]["timestamp"]} for entry in line]
        self.name = self.record("codex", turns, "› half a line")
        with patch.object(codex, "_asked", lambda record, read: read(client, "main")):
            client.call.return_value = {"goal": {"status": "blocked", "updatedAt": refused}}
            self.meanwhile = lambda: setattr(client.call, "side_effect", lambda *_a: (      # as it answers `allow`
                self.switch.write_text("continue_safety_pause = false\n"), client.call.return_value)[1])
            self.assertEqual((self.look(1), watch.seat_read(self.name).get("safety_pause")), (1, None))
            self.meanwhile, client.call.side_effect = bool, None
            self.switch.write_text("continue_safety_pause = true\n")
            for status, at, tries in (("active", refused, 0), ("paused", refused, 0),
                                      ("blocked", refused + 30, 0),     # by its model, in that turn
                                      ("blocked", refused, 1), ("blocked", refused, 0)):
                client.call.return_value = {"goal": {"status": status, "updatedAt": at}}
                self.assertEqual(self.look(1), tries, (status, at))
        self.assertTrue(self.beside)
        self.assertEqual((self.look(watch.GIVE_UP), self.typed), (0, []))   # its server cannot say

    def test_after_forty_minutes_the_next_try_waits_four(self):
        self.seat_refused()
        self.assertEqual([self.look(), self.look(40 * 60)], [1, 1])
        self.refuse_again()
        self.assertEqual([self.look(239), self.look(1)], [0, 1])
        self.assertEqual(self.typed, [])

    def test_a_pause_that_stands_all_night_costs_a_try_an_hour(self):
        self.seat_refused()
        minutes = []
        for minute in range(0, 24 * 60, 3):
            if self.look(180 if minute else 0):
                minutes.append(minute)
                self.refuse_again()     # at once in each turn: still the same pause
        self.assertEqual((minutes[:7], minutes[-1] - minutes[-2]), ([0, 3, 6, 9, 12, 15, 18], 60))
        self.now += 2 * watch.GIVE_UP   # it worked past that wait: a new pause
        self.refuse_again()
        self.assertEqual([self.look(), self.look(180)], [1, 1])

    def test_a_blank_or_asking_screen_holds_up_no_try(self):
        for pane in ("", "Would you like to run the following command?\n› 1. Yes, proceed (y)"):
            self.seat_refused()
            self.pane = pane
            self.assertEqual(self.look(), 1)

    def test_unsent_is_tried_there_again_and_only_an_older_launch_is_typed_into(self):
        self.answer = "unsent"
        self.seat_refused()
        self.assertEqual([self.look(), self.look(watch.STALL_WAIT)], [1, 1])
        self.assertEqual(self.typed, [])
        self.seat_refused()
        config.update_session(self.name, codex_queues=None)     # an older launch
        self.assertEqual([self.look(), self.look(watch.STALL_WAIT)], [0, 0])
        self.assertEqual(self.typed, [watch.SAFETY_LINE])

    def test_an_open_question_holds_back_no_try_and_is_not_answered(self, type_into=watch.type_into):
        typing = lambda _seat, text, *_a, veto, **_kw: not (veto(self.name) or self.typed.append(text))
        self.enterContext(patch.multiple(watch, type_into=type_into, type_checked=typing))
        said = watch.SAFETY_LINE + watch.STILL_ASKED
        for kind, tries, typed in (("cyber_policy", 1, [said]), ("server_overloaded", 0, [])):
            self.seat_refused(kind=kind)
            watch.seat_write(self.name, unasked={"text": "Which port?"})    # until its turn's end
            self.assertEqual((self.look(), self.tries[:1]), (tries, [(self.name, said)] * tries))
            watch.seat_write(self.name, unasked=None)
            watch.notify.record(self.name, "needs", "Which port?")
            self.assertEqual((self.look(watch.STALL_WAIT), self.tries[1:]), (tries, self.tries[:1]))
            config.update_session(self.name, codex_queues=None)     # an older launch
            self.assertEqual((self.look(), self.typed), (0, typed))
            self.assertEqual(watch.notify.last(self.name)["text"], "Which port?")
            self.tries.clear()

    def test_what_changes_before_the_keys_go_in_holds_them_back(self, type_into=watch.type_into):
        typing = lambda _seat, text, *_a, veto, **_kw: (
            self.meanwhile(), not (veto(self.name) or self.typed.append(text)))[1]
        self.enterContext(patch.multiple(watch, type_into=type_into, type_checked=typing,
                                         sync_title=lambda *_a, **_kw: None))
        stopped = self.enterContext(patch.object(harness.Harness, "goal_stopped", return_value=False))
        ask = lambda: watch.notify.record(self.name, "needs", "Should I go on?")
        for self.meanwhile in (lambda: self.switch.write_text("continue_safety_pause = false\n"),
                               lambda: config.set_seat_paused(self.name, True),
                               lambda: orch.mark_owner_closed(self.name),
                               lambda: setattr(stopped, "return_value", True), ask):
            self.switch.write_text("continue_safety_pause = true\n")
            stopped.return_value = False
            self.seat_refused()
            config.update_session(self.name, codex_queues=None)     # an older launch
            self.look()
            self.look(watch.STALL_WAIT)
            self.assertEqual(self.typed, [])
        self.look(60)       # the next look's line says the question is open
        self.assertEqual(self.typed, [watch.SAFETY_LINE + watch.STILL_ASKED])

    def test_a_line_typed_after_a_refused_turn_asks_for_that_turn_too(self):
        cfg, keyed = self.cfg | {"continue_safety_pause": True}, []
        typing = lambda _seat, text, *_a, typed, **_kw: (typed(), keyed.append(text))[1]
        owed = lambda: watch.seat_read(self.name).get("owed_lines")
        self.enterContext(patch.object(orch, "find", lambda _n: dict(self.seat, created=1)))
        self.enterContext(patch.object(watch, "type_checked", side_effect=typing))
        self.enterContext(patch.multiple(watch, takes_line=lambda *_a, **_k: True, _past_text=lambda *_a: None,
                                         composer_holds=lambda *_a, **_k: "empty", pane_unread=lambda *_a: False))
        long = "x" * watch.longest()
        for line, said in (("run X ended PASS.", ["run X ended PASS." + watch.REFUSED_TOO]),
                           (long, [])):     # no room: the refused turn goes on first
            self.seat_refused()
            config.update_session(self.name, codex_queues=None)     # its lines go in as keys
            watch.seat_write(self.name, owed_lines=[{"id": "1", "line": line}])
            watch.tell_owed(self.name, self.lines.append, cfg)
            self.assertEqual((keyed, bool(owed())), (said, True))
            if said:    # known by its mark: read as gone in, never typed again
                watch.seat_write(self.name, owed_lines=[{**owed()[0], "entered": owed()[0]["typed"]}])
                watch.tell_owed(self.name, self.lines.append, cfg)
                self.assertEqual((keyed, owed()), (said, None))
            keyed.clear()

    def test_a_model_chosen_goes_into_a_failed_turn_before_what_goes_on_with_it(self, type_into=watch.type_into):
        prompt, draft = ((seats.REPO / f"tests/fixtures/codex-{pane}-pane.txt").read_text()
                         for pane in ("prompt", "draft"))
        went, move = [], "/model gpt-5.6-luna --reasoning=high"

        def tmux(*args, **_kw):
            if "-l" in args:
                went.append(args[-1])
                self.pane = prompt.replace("Ask Codex to do anything", args[-1])
            elif args[-1] == "Enter":
                self.pane = prompt
            return 0, ""

        def goes_on():
            went.append(self.tries[-1][1])
            self.records(seats.started("turn-2"))

        self.taken = goes_on
        self.enterContext(patch.multiple(orch, tmux_out=tmux, find=lambda _name: self.seat))
        self.enterContext(patch.object(harness.Harness, "queue_result", self.continue_main))
        self.enterContext(patch.object(watch.time, "sleep"))
        self.enterContext(patch.multiple(
            watch, type_into=type_into, sync_title=lambda *_a: None, _wait_ready=lambda ready, name: ready(name),
            seat_editor=lambda *_a: {"tty": self.rollout}))
        for kind, line in ("cyber_policy", watch.SAFETY_LINE), ("server_overloaded", "continue"):
            with self.subTest(kind=kind):
                went.clear()
                self.seat_refused(kind=kind)
                self.hook()         # its prompt's: Codex runs none as a turn fails
                watch.owe_line(self.name, None, {"line": move, "switch": True})
                self.pane = draft   # text its owner left there keeps the move out no more than at rest
                self.assertEqual([bool(watch._past_text(self.seat, self.cfg, switch)) for switch in (False, True)],
                                 [False, True])
                self.pane = prompt
                for _ in range(3):
                    self.look(watch.STALL_WAIT)
                    watch.tell_owed(self.name, self.lines.append, self.cfg)
                self.assertEqual(went, [move, line])
                self.assertFalse(watch.takes_line(self.seat, self.cfg, switch=True))    # that turn runs

    def test_no_try_while_off_dry_or_stopped_otherwise(self):
        self.seat_refused()
        for off in ({}, {"continue_safety_pause": False}, {"continue_safety_pause": "yes"}):
            self.assertEqual(self.look(cfg=off), 0)
        self.assertEqual(self.look(dry=True), 0)
        self.assertEqual(sum(f"would continue {self.name}" in line for line in self.lines), 1)
        self.seat_refused(kind="server_overloaded")
        self.assertEqual(self.look(), 0)

    def test_permission_is_checked_again_before_writing(self):
        for self.meanwhile in (lambda: self.records(seats.started("turn-2")),
                               lambda: config.update_session(self.name, codex_queues=None),
                               lambda: config.set_seat_paused(self.name, True),
                               lambda: orch.mark_owner_closed(self.name),
                               lambda: self.switch.write_text("continue_safety_pause = false\n")):
            self.seat_refused()
            self.assertEqual((self.look(), watch.seat_read(self.name).get("safety_pause")), (1, None))
            if config.paused(self.name):
                self.assertNotIn(self.name, self.state["stalls"])


if __name__ == "__main__":
    unittest.main()
