"""While a seat is made, the rule under `agentkit · starting` stays as it was drawn, wherever
the motion clock stands.

The owner, 30 Nov 2026, after three builds of a light gliding there failed review on what a
resize, Ctrl+C or a slow terminal did to a screen drawn beside the making: "Leave them still".
Restart's rule moves (tests/test_key_restarting_moves_the_rule.py); a start's does not.
Black-box, on the home and the held making of
tests/test_key_the_header_says_a_session_is_starting.py.  Fails against `/bin/false`.
"""

import fcntl
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
import test_key_the_header_says_a_session_is_starting as starting
from test_key_the_header_says_a_session_is_starting import lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheRuleStaysStillWhileASeatIsMade(unittest.TestCase):
    setUp = starting.TheHeaderSaysASessionIsStarting.setUp
    named = starting.TheHeaderSaysASessionIsStarting.named

    def test_the_rule_is_as_drawn_at_every_moment_of_the_clock(self):
        self.named()
        rule = lines(self.menu.screen(colours=True))[1]
        with (self.state / ".session-fix-login.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.menu.keys("Enter")
            self.menu.wait(lambda screen: lines(screen)[0].startswith("agentkit · starting "))
            # past motion.WAIT and along a light's round (motion.BREATH), were there one
            for moment in ("1000.5", "1001.1", "1001.6"):
                (new := self.home.path / "clock.new").write_text(moment)
                new.replace(self.home.path / "clock")       # swapped whole, never half read
                time.sleep(0.3)         # room for several frames (motion.FRAME) to be drawn
                self.assertEqual(lines(self.menu.screen(colours=True))[1], rule, moment)


if __name__ == "__main__":
    unittest.main()
