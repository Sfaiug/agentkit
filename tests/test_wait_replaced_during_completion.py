"""A seat that clears or replaces its `ak wait` while the tick's wait pass marks the old one over
keeps what it wrote: the old wait's line is typed nowhere, a newer wait stays open, and the pass
goes on to tell the next seat its own line.  `test_wait`'s offline seats, the seat's newer word
written right after the over mark lands and before the pass reads the seat back.
"""

import unittest
from unittest.mock import patch

from test_wait import ENDED, OTHER, PR, SEAT, THEIRS, Wait
from agentkit import watch

NEXT = "20260101-1000-parser"
MERGED = "PR #12 merged; your wait is over. Decide the next step."


class ReplacedDuringCompletion(Wait):
    def setUp(self):
        super().setUp()
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.wait(PR, seat=OTHER)       # the seat after it in the pass, its wait over too
        self.ended()
        self.gh = {"state": "MERGED", "number": 12, "mergeCommit": None}

    def told_after_mark(self, newer):
        """The tick's wait pass with `newer`, the seat's next word, run the moment its wait is
        marked over: the lines typed, and the seat's wait after."""
        mark = watch.wait_mark

        def marked(name, wait, **marks):
            done = mark(name, wait, **marks)
            if done and name == SEAT and "over" in marks:
                newer()
            return done
        with patch.object(watch, "wait_mark", side_effect=marked):
            sent = self.tick()
        self.assertTrue(watch.seat_read(OTHER)["wait"]["told"])
        return sent, watch.seat_read(SEAT).get("wait")

    def test_a_newer_wait_on_another_run_stays_open(self):
        self.receipt(NEXT, OTHER)
        sent, wait = self.told_after_mark(lambda: self.wait(NEXT))
        self.assertEqual(sent, [MERGED])
        self.assertEqual((wait["on"], wait.get("over"), wait.get("told")), (NEXT, None, None))
        self.assertEqual(watch.waiting_on(SEAT)["on"], NEXT)

    def test_a_newer_wait_on_the_same_run_is_a_new_wait(self):
        def again():
            self.receipt(THEIRS, OTHER)             # going again
            with patch.object(watch.time, "time", return_value=10001):
                self.wait(THEIRS)
        sent, wait = self.told_after_mark(again)
        self.assertEqual(sent, [MERGED])
        self.assertEqual((wait["at"], wait.get("over"), wait.get("told")), (10001, None, None))
        self.ended()                                # ... told once it ends in its turn
        self.assertEqual(self.tick(), [ENDED])

    def test_a_wait_the_seat_cleared_stays_cleared(self):
        sent, wait = self.told_after_mark(lambda: watch.keep(SEAT, "Which schema comes first?"))
        self.assertEqual((sent, wait), ([MERGED], None))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ReplacedDuringCompletion(n)
                              for n in loader.getTestCaseNames(ReplacedDuringCompletion)
                              if n in vars(ReplacedDuringCompletion))


if __name__ == "__main__":
    unittest.main(verbosity=2)
