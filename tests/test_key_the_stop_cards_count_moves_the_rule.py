"""While the Stop card `x` asks on counts the seat's runs, the header's rule says so: still
before `motion.WAIT`, then its light glides, the card's lines as they were, and once the count
lands the card says how many runs stop and the rule is still again.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: ak runs as the
popup over a real seat of tests/fixtures/akseat.py in a person's true-colour terminal
(tests/fixtures/akterm.py) with its motion clock held (`AK_MOTION_CLOCK`).  The count is held
on a run whose record is a FIFO nobody writes until the test lets it go, as
tests/test_key_a_card_counting_on_eight_rows_is_drawn_once.py holds it.  Judges the screen
only at held moments of the clock, never a frame between.
"""

import os
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from test_key_a_card_counting_on_eight_rows_is_drawn_once import COUNTING, NAME, QUESTION
from test_key_restart_says_restarting import lines

COUNTED = "No runs stop with it"     # the held run's record let go empty: none of the seat's


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CountMovesTheRule(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        Seat(self.home, NAME, screen="claude-working-pane.txt",
             record={"created": int(time.time()) - 900})
        self.clock = self.home.root / "clock"
        self.at(1000.0)
        self.menu = Terminal(self.home, "attach", "--overlay", size=(100, 30),
                             env={"COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock),
                                  "AGENTKIT_SESSION": NAME})
        self.menu.wait(NAME)
        held = self.home.path / ".agentkit" / "runs" / "20260101-0000-held"
        held.mkdir(parents=True)
        self.record = held / "run.json"
        os.mkfifo(self.record)
        self.addCleanup(self.release)

    def release(self):
        """Every reader held on the record ends, on an empty one."""
        try:
            os.close(os.open(self.record, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass                # nobody is reading it

    def at(self, seconds):
        """Hold ak's motion clock at `seconds` via an atomic swap."""
        new = self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def rule(self):
        return self.menu.screen(colours=True).rstrip("\n").split("\n")[1]

    def wait_rule(self, holds, why, bound=10):
        """Row 2's coloured cells once `holds` them."""
        deadline = time.monotonic() + bound
        while not holds(rule := self.rule()):
            self.assertLess(time.monotonic(), deadline,
                            f"{why}; screen:\n{self.menu.screen(colours=True)!r}")
            time.sleep(0.05)
        return rule

    def card(self, screen):
        shown = lines(screen)
        return shown[next(n for n, line in enumerate(shown) if QUESTION in line):]

    def test_the_rule_glides_while_the_runs_are_counted(self):
        self.menu.keys("x")
        shown = self.menu.wait(lambda screen: QUESTION in screen and COUNTING in screen)
        card, chars = self.card(shown), lines(shown)[1]
        self.assertEqual(chars, "─" * len(chars))
        still = self.rule()             # the clock stands before motion.WAIT

        self.at(1000.5)
        first = self.wait_rule(lambda rule: rule != still, "rule did not light past motion.WAIT")
        self.assertEqual(lines(self.menu.screen())[1], chars)
        self.assertEqual(self.card(self.menu.screen()), card)

        self.at(1001.0)
        second = self.wait_rule(lambda rule: rule != first, "rule did not move on")
        self.assertNotEqual(second, still)
        self.assertEqual(lines(self.menu.screen())[1], chars)
        self.assertEqual(self.card(self.menu.screen()), card)

        self.release()
        self.menu.wait(lambda screen: COUNTED in screen and COUNTING not in screen)
        self.wait_rule(lambda rule: rule == still, "rule not still once the count landed")


if __name__ == "__main__":
    unittest.main()
