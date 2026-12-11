"""A pass that reaches a relaunched seat after its warm-up looks once: a screen still loading costs
it no wait, even one whose prompt draws right after that look, and its line goes in at the next
pass that finds its prompt.

In-process, on `test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready`'s seat.
"""

import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_a_relaunched_seat_is_typed_its_line_once_its_prompt_is_ready as ready
from agentkit import watch

LINE = [("-t", f"={ready.SEAT}:", "-l", watch.ACCOUNT_LINE), ("-t", f"={ready.SEAT}:", "Enter")]


class LooksOnce(unittest.TestCase):
    def setUp(self):
        self.seat = ready.RelaunchedPromptReady()
        self.seat.setUp()
        self.addCleanup(self.seat.doCleanups)

    def test_a_seat_still_loading_is_not_waited_for_and_takes_its_line_at_the_next_pass(self):
        seat = self.seat
        mark = seat.mark_moved()
        seat.clock.now += watch.INBOX_WARMUP + 24
        # Loading at the look, its prompt at every later read: a pass that reads again types the line.
        seat.screens = [ready.LOADING, ready.CODEX_PROMPT]
        watch.continue_turns(seat.cfg, lambda _line: None, accounts=True)
        self.assertEqual((seat.sent(), seat.clock.sleeps), ([], []))
        self.assertEqual(watch.seat_read(ready.SEAT).get("midturn"), mark)
        watch.continue_turns(seat.cfg, lambda _line: None, accounts=True)
        self.assertEqual(seat.sent(), LINE)
        self.assertIsNone(watch.seat_read(ready.SEAT).get("midturn"))


if __name__ == "__main__":
    unittest.main()
