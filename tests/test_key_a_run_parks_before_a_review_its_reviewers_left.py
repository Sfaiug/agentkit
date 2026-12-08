"""A run whose reviewers continue on continue-with marks parks before each review; a tick takes it
back.

The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
automatically back from the fallback model".  Black-box, staged as
tests/test_key_a_live_run_goes_back_to_its_main_marks.py stages its runs: built by beta-one,
continued off reviewer acme-two to beta-two, a run parks once round one is built; a tick has
acme-two review round one, or beta-two where acme-two is spent, parking no second time.  A run
continued off builder acme-one alone is reviewed with no park."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import boxable
from fixtures.fakeadapter import WORK
from test_key_a_live_run_goes_back_to_its_main_marks import BETA, Round, roles, verdicts


class Review(Round):
    """beta-one builds round one and signs acme in again; the review passes."""
    held, marks = {**BETA, "reviewers": ["beta-two"]}, {"reviewers": ["acme-two"]}

    @classmethod
    def turns(cls, back):
        return {**WORK, "sh": back}, "pass"

    def parks_once_round_one_is_built(self):
        self.assertEqual((self.waiting["state"], self.waiting["executor"]),
                         ("exhausted", "beta-one"))
        self.assertEqual(verdicts(self.waiting), [])
        self.assertIn("reviewers wait to go back to acme-two", self.waiting["error"])
        self.assertEqual(self.waiting["back_round"], 1)
        self.assertEqual(self.acme, [])

    def reviewed_by(self, reviewer, *beta):
        """Round one passed `reviewer`, beta's turns its refused one, its one build, and `beta`."""
        self.assertEqual((self.state["state"], self.state["review"]["reviewer"],
                          self.state["executor"]), ("pass", reviewer, "beta-one"))
        self.assertEqual(verdicts(self.state), ["PASS"])
        self.assertEqual(roles(self.fakes["codex"]), ["executor", "executor", *beta])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Back(Review, unittest.TestCase):
    def test_acme_two_back_the_run_parks_once_round_one_is_built(self):
        self.parks_once_round_one_is_built()

    def test_after_a_tick_acme_two_reviews_round_one_built_once_by_beta_one(self):
        why = "reviewers go back to acme-two: one of them can run again"
        self.assertIn(f"resumed {self.directory.name}: {why}", self.out.splitlines())
        self.reviewed_by("acme-two")
        self.assertEqual(self.state["reviewers"], ["acme-two"])
        self.assertFalse(self.state["continued"])
        self.assertEqual(roles(self.fakes["claude"]), ["reviewer"])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Spent(Review, unittest.TestCase):
    used = 100

    def test_acme_two_spent_the_run_parks_once_round_one_is_built_all_the_same(self):
        self.parks_once_round_one_is_built()

    def test_after_a_tick_beta_two_reviews_round_one_parking_no_second_time(self):
        self.assertEqual(self.out.count(f"resumed {self.directory.name}"), 1)
        self.reviewed_by("beta-two", "reviewer")
        self.assertEqual(self.state["continued"], {"reviewers": ["acme-two"]})
        self.assertEqual(roles(self.fakes["claude"]), [])


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class Builders(Review, unittest.TestCase):
    held, marks = BETA, {"workers": ["acme-one"]}

    def test_continued_off_acme_one_alone_round_one_is_reviewed_with_no_park(self):
        self.assertEqual([self.waiting["state"], *verdicts(self.waiting)], ["pass", "PASS"])
        self.assertNotIn("back_round", self.waiting)


if __name__ == "__main__":
    unittest.main()
