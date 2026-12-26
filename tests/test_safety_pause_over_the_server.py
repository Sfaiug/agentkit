"""With "Continue after safety pause" on, health resumes the main conversation through its
server regardless of the screen. Only a launch whose server takes no line is typed into."""
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import test_seat_error_record as seats
from agentkit import config, harness, orch, seat_options, watch
from agentkit.harness import codex


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Health(n) for n in vars(Health) if n.startswith("test_"))


class Health(seats.SeatErrorRecord):
    def setUp(self):
        super().setUp()
        self.answer, self.tries, self.words = "accepted", [], "Declined."
        self.enterContext(patch.object(harness.Harness, "continue_main", self.continue_main))
        self.state = watch.load_state()
        self.switch, self.meanwhile = config.HOME / config.CONFIG_NAME, bool
        self.switch.write_text("continue_safety_pause = true\n")

    def continue_main(self, name, expected, line, message_id, allow, deadline=None):
        self.tries.append((name, line))     # asked at all, whatever `allow` then says
        self.meanwhile()
        return self.answer if allow() else "unsent"

    def refused(self, kind="cyber_policy"):
        """The entries of a turn refused now."""
        stamp = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        words = self.words if kind == "cyber_policy" else "Declined."
        return [{**entry, "timestamp": stamp} for entry in seats.failed("codex", kind, None, words)]

    def seat_refused(self, **kind):
        self.name = self.record("codex", self.refused(**kind), "› half a line")
        self.rollout, = self.root.glob(f"rollout-*{self.seats:02d}.jsonl")

    def refuse_again(self):
        with self.rollout.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in self.refused())

    def look(self, after=0, cfg={"continue_safety_pause": True}, dry=False):
        """How many tries one look makes, `after` seconds on."""
        self.now, before = self.now + after, len(self.tries)
        watch.health(cfg, self.state, dry, self.lines.append)
        return len(self.tries) - before

    def test_it_goes_on_through_its_server_and_nothing_is_typed(self):
        self.seat_refused()
        self.assertEqual([self.look(), self.look(60)], [1, 0])
        self.assertEqual(self.tries, [(self.name, watch.SAFETY_LINE)])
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

    def test_its_owner_is_asked_only_once_a_try_brings_nothing(self, shaped=watch.notify.shaped):
        self.enterContext(patch.object(watch.notify, "shaped", shaped))
        again, off = lambda: (self.look(4), self.refuse_again()), lambda: self.look(cfg={})
        opened = lambda: (watch.forget(self.name, opening=True), self.look())
        paused = lambda: [(config.set_seat_paused(self.name, on), self.look()) for on in (True, False)]
        for self.answer, self.words in ("accepted", "403: rate limit reached."), ("unsent", ""):
            self.seat_refused(kind="server_overloaded")     # a stall of its own, before the refusal
            for minutes, asked, then in [(0, 0, bool), (60, 1, again)] + [(60, 0, again)] * 9 + [
                    (60, 0, bool), (59, 0, paused), (59, 0, off), (59, 0, bool), (59, 0, bool),
                    (2, 1, opened), (59, 0, bool), (2, 1, again), (1, 0, bool)]:
                self.look(minutes * 60)
                row = watch.session_state(self.name, stalls=self.state["stalls"])
                self.assertEqual((row["word"] == "needs you", "for an hour" in row["reason"]), (asked, asked))
                then()

    def test_the_hour_begins_anew_though_no_look_saw_it_paused_or_off(self):
        self.enterContext(patch.object(watch, "start_tick"))
        pause = lambda on: seat_options.press({"name": self.name, "paused": not on}, "pause")
        switch = lambda off: off or watch.safety_anew(config.session_records())     # as the menu does
        other = lambda _off: config.save(config.load() | {"remote_control": True})
        for turn, asked in ((pause, None), (switch, None), (other, "safety")):
            self.seat_refused()
            self.look()
            self.look(59 * 60)
            turn(True)
            turn(False)
            self.look(120)
            self.assertEqual(self.state["stalls"][self.name].get("kind"), asked)
            self.look(watch.GIVE_UP)
            self.look(watch.GIVE_UP)
            self.assertTrue(self.state["stalls"][self.name]["told"])

    def test_an_alert_stands_while_the_record_cannot_be_read(self, shaped=watch.notify.shaped):
        self.enterContext(patch.object(watch.notify, "shaped", shaped))
        self.seat_refused()
        self.look()
        self.look(watch.GIVE_UP)
        told = self.state["stalls"][self.name]
        whole = Path.open
        def unreadable(path, *args, **kwargs):
            if path == self.rollout:
                raise OSError("unreadable")
            return whole(path, *args, **kwargs)
        with patch.object(Path, "open", unreadable):
            self.look(60)
        self.look(60)
        self.assertEqual(self.state["stalls"][self.name], told)

    def test_an_alert_from_before_the_refusal_goes_and_a_question_stays(self, shaped=watch.notify.shaped):
        self.enterContext(patch.object(watch.notify, "shaped", shaped))
        self.enterContext(patch.object(seats.usage, "collect", return_value={"openai": {}}))
        cfg = self.cfg | {"continue_safety_pause": True}
        limited = seats.CASES[5][1:4]
        for limit, asked in ((False, None), (True, None), (True, "Which port?")):
            self.seat_refused(kind="server_overloaded")
            if limit:       # its alert is kept in the seat's record
                stamp = self.refused()[0]["timestamp"]
                with self.rollout.open("a") as out:
                    out.writelines(json.dumps({**entry, "timestamp": stamp}) + "\n"
                                   for entry in seats.failed("codex", *limited))
            self.look(cfg=cfg)
            self.look(watch.GIVE_UP, cfg)
            self.assertTrue(watch.notify.last(self.name)["watcher"])
            self.state["stalls"].get(self.name, {}).pop("notice", None)     # as an older ak left it
            watch.save_state(self.state)
            if asked:
                watch.notify.record(self.name, "needs", asked)
            self.now += 60
            self.refuse_again()
            self.look(cfg=cfg)
            self.assertEqual((watch.notify.last(self.name) or {}).get("text"), asked)

    def test_a_spent_account_is_parked_though_a_refusal_left_the_goal_blocked(self):
        self.enterContext(patch.object(seats.usage, "collect", return_value={"openai": {}}))
        self.seat_refused()
        client, self.answer = Mock(), "unsent"
        client.call.return_value = {"goal": {"status": "blocked", "updatedAt": self.now}}
        self.now += 60
        stamp = self.refused()[0]["timestamp"]
        with self.rollout.open("a") as out:
            out.writelines(json.dumps({**entry, "timestamp": stamp}) + "\n"
                           for entry in seats.failed("codex", *seats.CASES[4][1:4]))
        with patch.object(codex, "_asked", lambda record, read: read(client, "main")):
            self.assertEqual(self.look(cfg=self.cfg | {"continue_safety_pause": True}), 1)
        self.assertEqual([provider for provider, _ in self.marked], ["openai"])

    def test_a_goal_left_blocked_asks_its_owner_once_a_later_line_failed_for_an_hour(self):
        self.seat_refused()
        client, self.answer = Mock(), "unsent"
        client.call.return_value = {"goal": {"status": "blocked", "updatedAt": self.now}}
        self.now += 60
        stamp = self.refused()[0]["timestamp"]
        with self.rollout.open("a") as out:
            out.writelines(json.dumps({**entry, "timestamp": stamp}) + "\n"
                           for entry in seats.failed("codex", "server_overloaded", None, "Busy."))
        with patch.object(codex, "_asked", lambda record, read: read(client, "main")):
            self.assertEqual([self.look(), self.look(1800), self.look(1800)], [1, 1, 1])
        self.assertTrue(self.state["stalls"][self.name]["told"])
        self.assertEqual(self.typed, [])

    def test_a_refused_seats_account_is_still_looked_after(self):
        spent = {"openai": {"provider": "openai", "meters": [], "resets": 0,
                            "exhausted_until": self.now + 7200}}
        cfg, self.answer = self.cfg | {"continue_safety_pause": True}, "unsent"
        self.words = "Not shown under the cybersecurity rate limit."     # no word of the account
        self.seat_refused()
        with patch.object(seats.usage, "collect", return_value={"openai": {}}):
            watch.seat_write(self.name, usage_refusal={"line": "429", "at": self.now - 3600})
            self.look(cfg=cfg)
            self.assertIsNone(watch.seat_read(self.name).get("usage_refusal"))
        self.pane = "›"
        with patch.object(seats.usage, "collect", return_value=spent):
            self.look(180, cfg)
        self.assertEqual(watch.seat_read(self.name)["usage_wait"]["until"], self.now - 180 + 7200)
        self.assertEqual((self.typed, self.marked), ([], []))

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
            for status, at, tries in (("active", refused, 0), ("paused", refused, 0),
                                      ("blocked", refused + 30, 0),     # by its model, in that turn
                                      ("blocked", refused, 1), ("blocked", refused, 0)):
                client.call.return_value = {"goal": {"status": status, "updatedAt": at}}
                self.assertEqual(self.look(1), tries, (status, at))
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

    def test_no_try_while_off_dry_or_stopped_otherwise(self):
        self.seat_refused()
        for off in ({}, {"continue_safety_pause": False}, {"continue_safety_pause": "yes"}):
            self.assertEqual(self.look(cfg=off), 0)
        self.assertEqual(self.look(dry=True), 0)
        self.assertEqual(sum(f"would continue {self.name}" in line for line in self.lines), 1)
        self.seat_refused(kind="server_overloaded")
        self.assertEqual(self.look(), 0)

    def test_permission_is_checked_again_before_writing(self):
        def new_turn():
            with self.rollout.open("a") as out:
                out.write(json.dumps(seats.started("turn-2")) + "\n")

        for self.meanwhile in (new_turn, lambda: config.update_session(self.name, codex_queues=None),
                               lambda: config.set_seat_paused(self.name, True),
                               lambda: orch.mark_owner_closed(self.name),
                               lambda: self.switch.write_text("continue_safety_pause = false\n")):
            self.seat_refused()
            self.assertEqual((self.look(), watch.seat_read(self.name).get("safety_pause")), (1, None))
            if config.paused(self.name):
                self.assertNotIn(self.name, self.state["stalls"])


if __name__ == "__main__":
    unittest.main()
