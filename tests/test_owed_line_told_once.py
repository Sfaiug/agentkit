"""Overlapping tellers of one owed line log its delivery once: only the teller whose `owe_line`
retires the line logs it, writes a move's `switched` mark, and advances to the next owed line.
Any line for a relaunched seat but a move's goes in after the one that seat goes on with.
Offline: fixtures.seats.
"""

import unittest
from unittest.mock import patch

from fixtures.seats import NOW, RUN, SEAT, Seats
from agentkit import config, handback, record, watch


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

    def test_every_line_waits_for_the_one_a_relaunched_seat_goes_on_with(self):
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

        for sender in (owed, result, wait_end):
            with self.subTest(sender=sender.__name__):
                self.typed.clear()
                send = sender()
                watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE, NOW, launched=False)
                send()
                self.assertEqual(self.typed, [])
                watch.continue_turns(self.cfg, lambda _: None)
                send()
                self.assertEqual((self.typed[0], len(self.typed)), (watch.ACCOUNT_LINE, 2))

    def test_a_moves_line_waits_for_no_relaunch(self):
        watch.owe_line(SEAT, None, {"line": "/model opus", "switch": True})
        watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE, NOW, launched=False)
        watch.tell_owed(SEAT, lambda _: None, self.cfg)
        self.assertEqual(self.typed, ["/model opus"])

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
