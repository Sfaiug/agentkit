"""With "Continue after safety pause" on, health resumes the main conversation through its
server regardless of the screen. Only a launch whose server takes no line is typed into."""
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import unittest
from unittest.mock import Mock, patch

import test_seat_error_record as seats
from agentkit import config, harness, orch, watch
from agentkit.harness import codex


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Health(n) for n in vars(Health) if n.startswith("test_"))


SHAPED = watch.notify.shaped


class Health(seats.SeatErrorRecord):
    def setUp(self):
        super().setUp()
        self.answer, self.tries = "accepted", []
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
        return [{**entry, "timestamp": stamp} for entry in seats.failed("codex", kind, None, "Declined.")]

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

    def test_its_alert_is_over_once_the_session_goes_on(self):
        self.enterContext(patch.object(watch.notify, "shaped", SHAPED))
        alert = lambda after: (self.look(after), bool(watch.notify.last(self.name)))[1]

        def then(*entries):
            with self.rollout.open("a") as out:
                out.writelines(json.dumps(entry) + "\n" for entry in entries)

        self.seat_refused()
        self.assertEqual([alert(0), alert(watch.GIVE_UP)], [False, True])
        then(seats.started("turn-2"))
        self.assertTrue(alert(60))      # that try's turn may be refused too
        self.refuse_again()
        self.assertTrue(alert(watch.GIVE_UP))
        then(seats.started("turn-3"))
        self.assertEqual([alert(120), alert(60)], [True, False])
        then(*seats.failed("codex", "server_overloaded", None, "Busy."))    # typed past, as any is
        self.assertEqual([alert(0), alert(watch.STALL_WAIT)], [False, False])
        self.assertEqual(self.typed, [watch.CONTINUE_LINE])

    def alerted(self, **told):
        """A seat refused for an hour, its owner told; `told` fails in `notify` meanwhile."""
        self.enterContext(patch.object(watch.notify, "shaped", SHAPED))
        self.seat_refused()
        self.look()
        with patch.multiple(watch.notify, **told) if told else nullcontext():
            self.look(watch.GIVE_UP + 1)
        self.assertTrue(self.alert())

    def alert(self):
        return watch.notify.last(self.name)

    def turn(self, *entries):
        with self.rollout.open("a") as out:
            out.writelines(json.dumps(entry) + "\n" for entry in entries)

    def test_its_alert_stands_while_the_stop_does(self):
        unread = lambda: patch.object(harness.Harness, "safety_paused", side_effect=OSError)
        self.alerted()
        config.update_session(self.name, codex_queues=None)     # an older launch
        with unread():
            self.look(watch.STALL_WAIT)
        self.assertTrue(self.alert())
        self.turn(seats.started("turn-2"))
        read = watch.safety_continued

        def refused_since(*args):
            found = read(*args)
            self.refuse_again()
            return found
        with patch.object(watch, "safety_continued", refused_since):
            self.look(watch.STALL_WAIT)
        self.assertTrue(self.alert())

    def test_an_overload_told_over_a_refused_goal_stands_while_the_goal_is_unread(self):
        self.enterContext(patch.object(watch.notify, "shaped", SHAPED))
        self.seat_refused()
        refused, self.now = self.now, self.now + 60
        stamp = self.refused()[0]["timestamp"]
        self.turn(*({**entry, "timestamp": stamp}
                    for entry in seats.failed("codex", "server_overloaded", None, "Busy.")))
        client = Mock()
        client.call.return_value = {"goal": {"status": "blocked", "updatedAt": refused}}
        with patch.object(codex, "_asked", lambda record, read: read(client, "main")):
            self.look()
            self.look(watch.GIVE_UP + 1)
        self.assertIn("Busy.", self.alert()["text"])
        self.look(watch.STALL_WAIT)
        self.assertTrue(self.alert())
        self.turn(*seats.answered("codex", "Done."))
        self.look(watch.STALL_WAIT)
        self.assertIsNone(self.alert())

    def test_its_alert_goes_whatever_the_screen_or_the_meters_say(self):
        for pane, account in (("", None), ("› half a line", "waiting")):
            self.alerted()
            self.turn(*seats.answered("codex", "Fixed."))
            self.pane = pane
            with patch.object(watch, "seat_account", return_value=account):
                self.look(watch.STALL_WAIT)
            self.assertIsNone(self.alert())
            self.assertNotIn("told", self.state["stalls"].get(self.name, {}))

    def test_its_alert_goes_though_its_delivery_failed_or_the_tick_died(self):
        for told in ({"webhook": Mock(side_effect=config.Error("unreadable"))},
                     {"_write_event": Mock(side_effect=OSError("disk full"))}, {}):
            self.alerted(**told)
            if not told:
                self.state = watch.load_state()     # nothing saved since
            self.assertNotIn("told", self.state["stalls"][self.name])
            self.turn(*seats.answered("codex", "Fixed."))
            self.look(60)
            self.look(watch.STALL_WAIT)
            self.assertIsNone(self.alert())

    def test_an_alert_told_while_the_refusal_was_unread_goes_too(self):
        self.enterContext(patch.object(watch.notify, "shaped", SHAPED))
        self.seat_refused()
        config.update_session(self.name, codex_queues=None)     # an older launch
        with patch.object(harness.Harness, "safety_paused", side_effect=OSError):
            self.look()
            self.look(watch.GIVE_UP + 1)
        self.assertTrue(self.alert())
        self.turn(*seats.answered("codex", "Fixed."))
        self.look(watch.STALL_WAIT)
        self.assertIsNone(self.alert())

    def test_a_new_pause_has_an_hour_of_its_own(self):
        self.alerted()
        self.turn(*seats.answered("codex", "Fixed."))
        self.now += 610
        self.refuse_again()
        self.look()
        self.assertIsNone(self.alert())
        self.look(watch.STALL_WAIT)
        self.assertIsNone(self.alert())
        self.look(watch.GIVE_UP)
        self.assertTrue(self.alert())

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
                               lambda: orch.mark_owner_closed(self.name),
                               lambda: self.switch.write_text("continue_safety_pause = false\n")):
            self.seat_refused()
            self.assertEqual((self.look(), watch.seat_read(self.name).get("safety_pause")), (1, None))


if __name__ == "__main__":
    unittest.main()
