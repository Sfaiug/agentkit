"""A menu ak answers itself reads `needs you` once a pass's key has left it standing.

Black-box on `LimitSeat` of `tests/test_key_a_limit_menu_is_dismissed.py`, with its harness
drawing the menu again at Escape when `stands=True`: a menu left standing after a hook's look
or a tick reads `needs you` and stays `needs you`, reads `working` once shown its prompt and
the menu anew, never reads `needs you` when Escape closes it, and reads `working` before any
pass has tried it.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_a_limit_menu_is_dismissed import LimitSeat, MENU


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuLeftStandingReadsNeedsYou(LimitSeat, unittest.TestCase):
    def seat_record(self):
        return json.loads((self.home.path / ".agentkit/state/seat-acme.json").read_text())

    def test_a_standing_menu_reads_needs_you_after_a_failed_turns_hook_looks(self):
        seat = self.seat(MENU, stands=True)
        self.fire("StopFailure", {"error": "rate_limit"}, pane=seat)
        self.assertIn("\x1b", seat.typed())
        self.assertEqual(self.seat_record().get("word"), "needs you")
        self.assertEqual(self.word(), "needs you")
        self.assertEqual(self.word(), "needs you")

    def test_a_standing_menu_reads_needs_you_after_one_tick_then_working_when_drawn_anew(self):
        seat = self.seat(MENU, stands=True)
        self.fire("StopFailure", {"error": "rate_limit"})
        self.tick()
        self.assertIn("\x1b", seat.typed())
        self.assertEqual(self.seat_record().get("word"), "needs you")
        self.assertEqual(self.word(), "needs you")
        seat.show("claude-prompt-pane.txt")
        self.assertNotEqual(self.word(), "needs you")
        seat.show(MENU)
        self.assertEqual(self.word(), "working")

    def test_a_menu_that_closes_at_escape_never_reads_needs_you(self):
        for event, payload in (("Stop", {}), ("StopFailure", {"error": "rate_limit"})):
            with self.subTest(after=event):
                seat = self.seat(MENU)
                self.fire(event, payload, pane=seat)
                self.assertEqual(seat.typed(), "\x1b")
                self.assertNotEqual(self.seat_record().get("word"), "needs you")
                self.assertNotEqual(self.word(), "needs you")
        seat = self.seat(MENU)
        self.fire("StopFailure", {"error": "rate_limit"})
        self.tick()
        self.assertEqual(seat.typed(), "\x1b")
        self.assertNotEqual(self.seat_record().get("word"), "needs you")
        self.assertNotEqual(self.word(), "needs you")

    def test_a_menu_no_pass_has_seen_reads_working_even_with_malformed_stood(self):
        seat = self.seat(MENU, stands=True)
        self.assertEqual(self.word(), "working")
        self.assertEqual(seat.typed(), "")
        for bad in (None, True, 1, "x", {}, [], ["only"]):
            with self.subTest(stood=bad):
                record = self.seat_record()
                self.home.write(".agentkit/state/seat-acme.json", {**record, "stood": bad})
                self.assertEqual(self.word(), "working")


if __name__ == "__main__":
    unittest.main()
