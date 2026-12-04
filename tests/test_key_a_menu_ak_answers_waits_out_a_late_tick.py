"""A menu ak answers itself still reads `working` when the tick's pass comes late.

On the fixtures of `test_key_a_menu_ak_answers_itself_never_reads_needs_you.py`, the clock
injected: five minutes after Claude's limit menu was first read, with no key sent yet, the seat
reads `working`, and a minute past `ANSWER_WAIT` too while a tick begun inside that wait holds
the tick lock.  It reads `needs you` once that tick has ended, and under a tick begun before the
menu was read or past the wait; a question no rule answers reads `needs you` throughout.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import ROOT

LATE = ("import json, os, sys; sys.path.insert(0, sys.argv[1]); from agentkit import watch\n"
        "name = sys.argv[2]\n"
        "began, wait = watch.seat_read(name)['began'], watch.ANSWER_WAIT\n"
        "words = {'five minutes in': watch.session_state(name, now=began + 300)['word']}\n"
        "with watch.tick_lock():\n"
        "    for case, started in (('a tick begun before the menu was read', -1),\n"
        "                          ('a tick begun past the wait', wait + 5),\n"
        "                          ('a tick begun inside the wait', wait - 5)):\n"
        "        os.utime(watch.tick_lock_path(), (began + started,) * 2)\n"
        "        words[case] = watch.session_state(name, now=began + wait + 60)['word']\n"
        "words['that tick ended'] = watch.session_state(name, now=began + wait + 60)['word']\n"
        "print(json.dumps(words))\n")
MENU = {"five minutes in": "working", "a tick begun before the menu was read": "needs you",
        "a tick begun past the wait": "needs you", "a tick begun inside the wait": "working",
        "that tick ended": "needs you"}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuAkAnswersWaitsOutALateTick(unittest.TestCase):
    def test_a_menu_waits_out_a_tick_begun_inside_its_wait_and_a_question_needs_you(self):
        with Home() as home:
            for name, screen, words in (("acme", "claude-limit-menu-pane.txt", MENU),
                                        ("beta", "claude-question-pane.txt",
                                         dict.fromkeys(MENU, "needs you"))):
                Seat(home, name, screen=screen)
                self.assertEqual(home.ak("orch", "why", name).code, 0)
                late = home.run(sys.executable, "-c", LATE, str(ROOT), name)
                self.assertEqual(late.code, 0, late.err)
                self.assertEqual(json.loads(late.out), words, name)


if __name__ == "__main__":
    unittest.main()
