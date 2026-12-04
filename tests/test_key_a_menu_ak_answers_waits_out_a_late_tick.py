"""A menu ak answers itself still reads `working` when the tick's pass comes two minutes late.

On the fixtures of `test_key_a_menu_ak_answers_itself_never_reads_needs_you.py`, the clock
injected: five minutes after Claude's limit menu was first read, with no key sent yet, the seat
reads `working`; a question no rule answers reads `needs you` at once.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import ROOT

LATE = ("import json, sys; sys.path.insert(0, sys.argv[1]); from agentkit import watch\n"
        "began = watch.seat_read(sys.argv[2])['began']\n"
        "print(json.dumps(watch.session_state(sys.argv[2], now=began + 300)))\n")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersWaitsOutALateTick(unittest.TestCase):
    def test_five_minutes_on_the_menu_reads_working_and_a_question_needs_you(self):
        with Home() as home:
            for name, screen, word in (("acme", "claude-limit-menu-pane.txt", "working"),
                                       ("beta", "claude-question-pane.txt", "needs you")):
                Seat(home, name, screen=screen)
                self.assertEqual(home.ak("orch", "why", name).code, 0)
                late = home.run(sys.executable, "-c", LATE, str(ROOT), name)
                self.assertEqual(late.code, 0, late.err)
                self.assertEqual(json.loads(late.out)["word"], word, name)


if __name__ == "__main__":
    unittest.main()
