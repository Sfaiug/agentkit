"""A landing fix's re-review, none of whose turns ran, begins as a round's review does: a
reviewer of a writer's lab gives way to a marked reviewer of another lab with usage left.

The owner, 18 Nov 2026: "Reviewer and executor should come from different labs. I want this
to be the case if chosen models allow it."; 22 Nov: "Own lab reviews when spent".  opus builds;
fable, of opus's lab, and astra, of another, are marked to review and none is named.  astra's
window is spent until after round one, so fable reviews it and it passes; the line's check is
red, the fixer fixes, and astra, its window reset, reviews the fix.  Black-box, staged as
tests/test_key_writer_reviews_only_without_room.py's `ResumeAfterPassedReview`.  A top-up
ahead of a reset, and a refill after a resume's pick of a review entered again, go unseen
(the owner, 1 Dec 2026: "Leave it").
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_writer_reviews_only_without_room import fixed_on_landing, roles


class FixReviewedOnAnotherLab(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        fixed_on_landing(cls, ["opus", "fable", "astra"], ["fable", "astra"])

    def test_fable_reviewed_round_one_while_astra_was_spent(self):
        self.assertEqual(self.landing["round_summaries"][-1]["verdict"], "PASS")
        self.assertEqual(self.landing["review"]["reviewer"], "fable")
        self.assertEqual(self.landing["state"], "waiting")

    def test_astra_reviews_the_fix_and_it_merges(self):
        self.assertEqual(self.checked.code, 0, self.checked.out + self.checked.err)
        self.assertEqual([(run["role"], run["argv"][0]) for run in self.fakes["claude"].runs()],
                         [("executor", "claude-opus-5-5"), ("reviewer", "claude-fable-5-1"),
                          ("fixer", "claude-opus-5-5")])
        self.assertEqual(roles(self.fakes["codex"]), ["reviewer"])
        self.assertEqual((self.state["reviewer"], self.state["review"]["reviewer"]),
                         ("astra", "astra"))
        self.assertEqual((self.state["state"], self.state.get("merged")), ("pass", True))


if __name__ == "__main__":
    unittest.main()
