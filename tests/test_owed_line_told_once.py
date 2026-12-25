"""Overlapping tellers of one owed line log its delivery once: only the teller whose `owe_line`
retires the line logs it, writes a move's `switched` mark, and advances to the next owed line.
Offline: fixtures.seats.
"""

import unittest
from unittest.mock import patch

from fixtures.seats import SEAT, Seats
from agentkit import watch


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
        log = []
        watch.owe_line(SEAT, None, {"line": "acme update"})
        watch.relaunched(SEAT, "codex", watch.ACCOUNT_LINE, watch.time.time(), launched=False)
        for look_or_tick in (watch.tell_owed, lambda *_: watch.continue_turns(self.cfg, log.append),
                             watch.tell_owed):
            look_or_tick(SEAT, log.append, self.cfg)
        self.assertEqual(log, [f"told {SEAT}: {watch.ACCOUNT_LINE}", f"told {SEAT}: acme update"])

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
