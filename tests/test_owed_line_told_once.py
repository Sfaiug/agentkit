"""Overlapping tellers of one owed line log its delivery once: only the teller whose `owe_line`
retires the line logs it, writes a move's `switched` mark, and advances to the next owed line.
Any line for a relaunched seat but a move's goes in after the one that seat goes on with.
Offline: fixtures.seats.
"""

import unittest
from unittest.mock import patch

from fixtures.seats import NOW, RUN, SEAT, Seats
from agentkit import config, handback, notify, orch, record, watch


class OwedLineToldOnce(Seats):
    def test_overlapping_tellers_log_one_owed_line_once(self):
        log, line = [], "acme update"
        mark = watch._mark(watch.pinned(self.seat), line)
        self.assertTrue(watch.owe_line(SEAT, None, {"line": line, "typed": mark}))
        owe_line = watch.owe_line
        interleaved = False

        def retire(*args, **kwargs):
            nonlocal interleaved
            if not interleaved:
                interleaved = True
                watch.tell_owed(SEAT, log.append, self.cfg)
            return owe_line(*args, **kwargs)

        with patch.object(watch, "owe_line", side_effect=retire):
            watch.tell_owed(SEAT, log.append, self.cfg)
        self.assertIsNone(watch.seat_read(SEAT).get("owed_lines"))
        self.assertEqual(log, [f"told {SEAT}: {line}"])

    def test_a_line_owed_waits_for_the_one_a_relaunched_seat_goes_on_with(self):
        directory = config.RUNS / RUN
        ended = {"run_id": RUN, "title": "Task acme parser", "state": "fail", "verdict": "FAIL",
                 "launched_session": SEAT, "started_at": NOW - 600, "finished_at": NOW - 60}

        def owed():
            watch.owe_line(SEAT, None, {"line": "acme update"})
            return lambda: watch.tell_owed(SEAT, lambda _: None, self.cfg)

        def result():
            directory.mkdir(parents=True, exist_ok=True)
            record.save_state(directory, ended)
            return lambda: handback.hand_back(record.read_state(directory), directory,
                                              lambda _: None, self.cfg)

        def wait_end():
            self.wait_line()
            return self.tick

        def parked():
            return lambda: watch.tell_parked(RUN, "round 1 execute", SEAT, lambda _: None)

        def nudge():
            return lambda: watch.type_into(self.seat, "continue", lambda _: None)

        def merge_question():
            return lambda: watch.ask_inbox(self.cfg, "Merge? yes/no", "acme/pull/9", "abc", lambda _: None)

        self.enterContext(patch.object(handback, "launcher_watched", return_value=True))
        self.enterContext(patch.object(config, "inbox", return_value=SEAT))
        self.enterContext(patch.object(orch, "ensure", return_value=False))
        cards = self.enterContext(patch.object(notify, "shaped", return_value=0))
        for sender in (owed, result, wait_end, parked, nudge, merge_question):
            with self.subTest(sender=sender.__name__):
                self.typed.clear()
                send = sender()
                watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE, NOW, launched=False)
                send()
                self.assertEqual(self.typed, [])
                cards.assert_not_called()       # nor told as a card instead
                watch.continue_turns(self.cfg, lambda _: None)
                send()
                self.assertEqual((self.typed[0], len(self.typed)), (watch.ACCOUNT_LINE, 2))
            # nor before a model chosen for it: the turn begun first would run on the old one
            with self.subTest(sender=sender.__name__, first="/model opus"):
                self.typed.clear()
                watch.owe_line(SEAT, None, {"line": "/model opus", "switch": True})
                send = sender()
                send()
                watch.tell_moves(SEAT, lambda _: None, self.cfg)
                send()
                self.assertEqual((self.typed[0], len(self.typed)), ("/model opus", 2))

    def test_a_move_goes_in_behind_a_line_begun_before_it_and_none_is_tried_while_paused(self):
        begun = watch._mark({**watch.pinned(self.seat), "created": 9}, "acme update")   # and lost
        for owed in {"line": "acme update", "typed": begun}, {"line": "/model opus", "switch": True}:
            watch.owe_line(SEAT, None, owed)
        config.set_seat_paused(SEAT, True)
        with patch.object(watch.time, "sleep", side_effect=AssertionError("it waits for play")):
            watch.tell_moves(SEAT, lambda _: None, self.cfg)
        self.assertEqual(self.typed, [])
        config.set_seat_paused(SEAT, False)
        watch.tell_moves(SEAT, lambda _: None, self.cfg)
        self.assertEqual(self.typed, ["acme update", "/model opus"])

    def test_a_moves_line_waits_for_no_relaunch(self):
        watch.owe_line(SEAT, None, {"line": "/model opus", "switch": True})
        watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE, NOW, launched=False)
        watch.tell_owed(SEAT, lambda _: None, self.cfg)
        self.assertEqual(self.typed, ["/model opus"])

    def test_the_line_a_reopened_seat_goes_on_with_waits_for_a_move_and_spends_no_try(self):
        go_on = lambda: watch.continue_turns(self.cfg, lambda _: None)
        begun = watch._mark({**watch.pinned(self.seat), "created": 9}, "acme update")   # and lost
        for ahead in [], [{"line": "acme update", "typed": begun}]:
            with self.subTest(ahead=ahead):
                self.typed.clear()
                watch.relaunched(SEAT, "codex", watch.MIDTURN_LINE, NOW, launched=False)
                for owed in *ahead, {"line": "/model opus", "switch": True}:
                    watch.owe_line(SEAT, None, owed)
                self.free = False       # the move cannot go in yet
                for _ in range(0 if ahead else watch.MIDTURN_TRIES + 1):
                    go_on()
                    watch.tell_owed(SEAT, lambda _: None, self.cfg)
                self.assertEqual(self.typed, [])
                self.free = True
                for _ in range(2):
                    go_on()
                    watch.tell_moves(SEAT, lambda _: None, self.cfg)
                self.assertEqual(self.typed, [watch.MIDTURN_LINE, "acme update", "/model opus"] if ahead
                                 else ["/model opus", watch.MIDTURN_LINE])

    def test_a_move_lost_is_typed_again_before_any_other_line_and_one_never_taken_lets_them_past(self):
        move, nudge = "/model opus", lambda: watch.type_into(self.seat, "continue", lambda _: None)

        def tmux(*args, **kwargs):
            if "-l" in args and args[-1] == move and self.drops:      # its harness drops those keys
                self.drops -= 1
                return 0, ""
            return self.tmux(*args, **kwargs)
        orch.tmux_out.side_effect = tmux
        for self.drops, went in (1, [move, "continue"]), (99, ["continue"]):
            with self.subTest(went=went):
                self.typed.clear()
                watch.seat_write(SEAT, owed_lines=None)
                watch.owe_line(SEAT, None, {"line": move, "switch": True})
                for minute in range(0, 15, 3):
                    with patch.object(watch, "clock", return_value=NOW + 60 * minute):
                        if "continue" not in self.typed:
                            nudge()         # a tick comes to it before what is owed
                        watch.tell_owed(SEAT, lambda _: None, self.cfg)
                self.assertEqual(self.typed, went)

    def test_what_lets_other_lines_past_a_move_typed_long_ago(self):
        move = {"line": "/model opus", "switch": True, "typed_at": NOW - watch.UNSEEN_FOR}
        for owed, held in (([move], True),      # paused since that typing was lost: typed again first
                           ([{**move, "retyped": True}], False),
                           ([{**move, "entered": {"line": 1}}], False),
                           ([{**move, "answered": {"line": 1}}], False),
                           ([{**move, "retyped": True, "typed_at": NOW - watch.UNSEEN_FOR + 1}], True),
                           # nor does a line begun as long ago, ahead of a move untyped
                           ([{**move, "line": "acme update", "switch": False, "entered": {"line": 1}},
                             {"line": "/model opus", "switch": True}], True)):
            with self.subTest(owed=owed):
                watch.seat_write(SEAT, owed_lines=owed)
                self.assertEqual(watch.waits_behind(SEAT, "continue"), held)

    def test_late_switch_teller_writes_no_switched_mark_and_logs_nothing(self):
        log, first, second = [], "/model claude-fable-5-1", "/effort xhigh"
        pin = watch.pinned(self.seat)
        watch.owe_line(
            SEAT, None,
            {"line": first, "switch": True, "typed": watch._mark(pin, first)},
            {"line": second, "switch": True, "typed": watch._mark(pin, second)},
        )
        owe_line = watch.owe_line
        interleaved = False
        now = [100.0]

        def retire(*args, **kwargs):
            nonlocal interleaved
            if not interleaved:
                interleaved = True
                now[0] = 200.0
                watch.tell_owed(SEAT, log.append, self.cfg)
            return owe_line(*args, **kwargs)

        with patch.object(watch.time, "time", side_effect=lambda: now[0]), \
                patch.object(watch, "owe_line", side_effect=retire):
            watch.tell_owed(SEAT, log.append, self.cfg)
        state = watch.seat_read(SEAT)
        self.assertIsNone(state.get("owed_lines"))
        # outer captured 100.0 before inner retired both lines at 200.0; outer's late retire must
        # neither log again nor overwrite `switched` with its stale 100.0
        self.assertEqual(state.get("switched"), 200.0)
        self.assertEqual(log, [f"told {SEAT}: {first}", f"told {SEAT}: {second}"])


if __name__ == "__main__":
    unittest.main()
