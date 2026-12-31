"""A run parked for its review names no executor's window.

opus alone builds; astra, on another provider, alone reviews.  After the build both windows
are spent, so the run parks for its review.  Only a reviewer's window lets it go on, and the
tick picks that reviewer when it resumes the run: `ak run status` names no window of its own,
which could part from the tick's pick, and says `waiting for a provider window` -- both while
opus is spent and once its window has reset.  Black-box, staged as
tests/test_key_a_parked_review_resumes_onto_another_provider.py stages it.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.clock import WallClock
from test_key_a_parked_review_resumes_onto_another_provider import SHORTAGE, park


class ParkedReviewNamesNoExecutorsWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = park(cls, ["astra"])
        cls.spent = home.ak("run", "status", cls.run_dir.name)
        WallClock(home).advance(SHORTAGE + 1)
        cls.refilled = home.ak("run", "status", cls.run_dir.name)

    def test_both_windows_spent_after_the_build_park_it_for_its_review(self):
        self.assertEqual(self.ran.code, 1, self.ran.out + self.ran.err)
        self.assertEqual((self.parked["state"], self.parked["executor"]), ("exhausted", "opus"))

    def test_while_both_are_spent_it_waits_for_a_provider_window(self):
        self.assertEqual(self.spent.code, 0, self.spent.err)
        self.assertIn("waiting for a provider window", self.spent.out)

    def test_once_opus_s_window_resets_it_still_does(self):
        self.assertEqual(self.refilled.code, 0, self.refilled.err)
        self.assertIn("waiting for a provider window", self.refilled.out)


if __name__ == "__main__":
    unittest.main()
