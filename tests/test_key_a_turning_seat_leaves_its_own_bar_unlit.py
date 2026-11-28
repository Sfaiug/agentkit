"""A seat whose word turns `needs you` leaves its own bar's right end unlit.

The owner, 24 Nov 2026: the bar under a session pulses "when another session starts needing
you".  Every other bar's right end lights twice (tests/test_key_the_bar_pulses_on_news.py, whose
server, seats and notes this runs on); the turning seat's own, which counts the others, stays
its own yellow throughout, as the news is that seat itself.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_the_bar_pulses_on_news import LINE, LIT, YELLOW, Bars


class ATurningSeatLeavesItsOwnBarUnlit(Bars):
    def test_the_turning_seats_own_right_end_stays_its_own_yellow(self):
        self.turn("beta", "claude-question-pane.txt")
        (call,) = self.queued()
        flag = call[0][3]
        self.settle()
        others, one = "! 2 other seats need you", "! 1 other seat needs you"
        for name, end in (("acme", others), ("gamma", one)):
            self.assertEqual(self.noted(name), [(flag, LIT, end), ("", YELLOW, end)] * 2, name)
        self.assertEqual(self.noted("beta"), [(flag, YELLOW, one), ("", YELLOW, one)] * 2)
        said = self.home.tmux("display-message", "-p", "-t", "=beta:", f"#{{E:{LINE}}}")
        self.assertIn(f"#[range=right]#[fg=#{YELLOW},bold]{one}", said.out)


if __name__ == "__main__":
    unittest.main()
