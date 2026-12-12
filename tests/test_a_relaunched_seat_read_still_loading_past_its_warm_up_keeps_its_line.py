"""A relaunched seat every read of a pass past its warm-up finds still loading is typed nothing,
waited for by nothing and keeps its mark; a later pass that reads its prompt types the line.

In-process, on `test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready`'s seat.
"""

import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready as ready
from agentkit import watch

LINE = [("-t", f"={ready.SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={ready.SEAT}:", "Enter")]


class StillLoading(unittest.TestCase):
    def setUp(self):
        self.seat = ready.RelaunchedPromptReady()
        self.seat.setUp()
        self.addCleanup(self.seat.doCleanups)

    def test_its_line_waits_for_a_later_pass_that_reads_its_prompt(self):
        seat = self.seat
        mark = seat.mark_moved()
        seat.clock.now += watch.INBOX_WARMUP + 24
        seat.screens = [ready.LOADING]
        watch.continue_turns(seat.cfg, lambda _line: None, accounts=True)
        self.assertEqual((seat.sent(), seat.clock.sleeps), ([], []))
        self.assertEqual(watch.seat_read(ready.SEAT).get("midturn"), mark)
        seat.screens = [ready.CODEX_PROMPT]
        watch.continue_turns(seat.cfg, lambda _line: None, accounts=True)
        self.assertEqual(seat.sent(), LINE)
        self.assertIsNone(watch.seat_read(ready.SEAT).get("midturn"))


if __name__ == "__main__":
    unittest.main()
