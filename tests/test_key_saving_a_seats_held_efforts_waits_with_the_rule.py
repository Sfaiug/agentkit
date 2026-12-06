"""Saving the non-orchestrator efforts a seat's `c` page holds waits, as every wait does
(menu.waited): while another writer holds the seat's record lock, the header names `saving`,
`saving <seat>'s efforts` stands beside the spinner, no `esc back` is offered, Esc typed during
the wait is let go, and the rule's rainbow glides past `motion.WAIT` with its characters
unchanged; once the lock is let go, the page closes and the record holds the stepped effort.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: the screen of
tests/test_key_a_seats_model_change_waits_with_the_rule.py, judged as it judges it, the seat's
record lock held by this test until ak waits on it.  Fails against `/bin/false`.
"""

import fcntl
import json
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_a_job_keeps_a_run_changed_while_it_adopts_it import waited_on
import test_key_a_seats_model_change_waits_with_the_rule as model_change
from test_key_restart_says_restarting import SEAT, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SavingASeatsHeldEffortsWaitsWithTheRule(unittest.TestCase):
    setUp, at, wait_rule = (model_change.ASeatsModelChangeWaitsWithTheRule.setUp,
                            model_change.ASeatsModelChangeWaitsWithTheRule.at,
                            model_change.ASeatsModelChangeWaitsWithTheRule.wait_rule)

    def test_saving_a_workers_effort_waits_with_the_rule_then_closes(self):
        # Opus 5.5 is orchestrator and worker: three Rights land on its worker effort (xhigh -> max)
        self.term.keys("Right", "Right", "Right", "Space", "z")   # z, ignored, ends the blink
        self.term.wait(lambda screen: any(
            line.startswith("› Opus 5.5") and "max" in line.split("■", 1)[1]
            for line in lines(screen) if "■" in line))

        self.at(1001.0)
        lock = self.state / f".session-{SEAT}.lock"
        with lock.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.keys("Escape")
            deadline = time.monotonic() + 30
            while not waited_on(lock):
                self.assertLess(time.monotonic(), deadline,
                                f"ak never started the save; it shows:\n{self.term.screen()}")
                time.sleep(0.05)

            spun = re.compile(rf"^  \S saving {SEAT}'s efforts$")
            shown = self.term.wait(lambda screen: any(map(spun.match, lines(screen))))
            self.assertRegex(lines(shown)[0], r"^agentkit · config · saving +\d\d:\d\d$")
            self.assertNotIn("esc back", shown)
            still_rule = self.term.screen(colours=True).rstrip("\n").split("\n")[1]
            chars = lines(shown)[1]
            self.assertEqual(chars, "─" * len(chars))

            # past motion.WAIT (0.15 s): two held moments show the rule's colours move, same chars
            self.at(1001.5)
            first_rule = self.wait_rule(still_rule, "rule did not light past motion.WAIT")
            self.assertEqual(lines(self.term.screen())[1], chars)
            self.at(1002.0)
            second_rule = self.wait_rule(first_rule, "rule colours did not move at next moment")
            self.assertNotEqual(second_rule, first_rule)
            self.assertEqual(lines(self.term.screen())[1], chars)
            self.assertTrue(any(map(spun.match, lines(self.term.screen()))))

            # Esc typed during the wait is let go; the wait stays up and keeps moving
            self.term.keys("Escape")
            self.at(1002.4)
            self.wait_rule(second_rule, "wait did not keep moving after Esc")
            still_waiting = self.term.screen()
            self.assertTrue(any(map(spun.match, lines(still_waiting))))
            self.assertNotIn("esc back", still_waiting)

        closed = self.term.wait("esc leave")
        self.assertNotIn("␣ main", closed)
        self.assertEqual(json.loads(self.record.read_text())["efforts"]["opus"]["exec_effort"],
                         "max")


if __name__ == "__main__":
    unittest.main()
