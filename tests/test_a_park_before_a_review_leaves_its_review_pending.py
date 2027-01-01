"""A run parked before a review for its reviewers (`roundloop.review`) leaves it pending, so no
stop there needs a builder again; its resume checks the round again, meeting no target moved since,
nor once that review begins.  A pending review no reviewer began parks as it resumes; checks-only
(decided once), a round its fix park took and an open review, checked again, never park."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import roundloop, staffing, transitions, turns


class ParkBeforeAReview(Sandbox):
    def rounds(self, scratch=True, **state):
        """(review, park, records saved, rounds checked) of round one built, reviewers continued."""
        review, saved, checked = Mock(return_value="PASS"), [], []
        (self.root / "round-1").mkdir(exist_ok=True)
        lp = SimpleNamespace(state={"rounds": 1, "round_summaries": [], "executor": "beta-one",
                                    "continued": {"reviewers": ["acme-two"]}, **state},
                             cfg={}, rnd=0, scratch=scratch, wt=self.root, upstream="HEAD",
                             run_dir=self.root, round_dir=self.root / "round-1", context="", executor="beta-one",
                             save=lambda: saved.append(dict(lp.state)), log=lambda line: None)
        with patch.multiple(roundloop, execute=lambda *_: "built", _review=review,
                            verify_work=lambda lp: lp.state.update(step="done-when")
                            or checked.append(lp.rnd) or (True, ""),
                            settled_gate=lambda lp: None, needs_base_proof=lambda lp: False,
                            first_review_ceiling=lambda *_, **_kw: None), \
                patch.multiple(transitions, round_allowed=lambda lp: lp.rnd < 1,
                               allowed_rounds=lambda lp: 1):
            try:
                roundloop.rounds(lp)
            except turns.QuotaDry as park:
                return review, park, saved, checked
        return review, None, saved, checked

    def unparked(self, **state):
        """Nothing pending, so a stop before its review resumes its round as ever."""
        review, park, saved, _ = self.rounds(**state)
        self.assertIsNone(park)
        self.assertFalse([each for each in saved if "review_pending" in each])
        return review.call_count

    def test_it_parks_its_review_pending_so_a_stop_there_needs_no_builder(self):
        review, park, saved, _ = self.rounds()
        self.assertEqual((park.back_round, review.called), (1, False))
        self.assertEqual(saved[-1]["review_pending"]["round"], 1)
        self.assertFalse(staffing.resume_needs_executor(saved[-1]))

    def test_its_resume_checks_the_round_again_but_meets_no_target_moved_since(self):
        saved = self.rounds()[2]
        review, park, _, checked = self.rounds(**saved[-1], back_round=1)
        self.assertEqual((park, checked, review.call_count), (None, [1], 1))
        # its review begun, a stop at its reviewer's step leaves the record that review rewrote
        lp = SimpleNamespace(state=saved[-1], rnd=1, scratch=True, review_sid=None, upstream="origin/main",
                             dir=lambda name: self.root / name, step=Mock(side_effect=OSError))
        self.assertRaises(OSError, roundloop.review, lp, "", True, "")
        lp.step.assert_called_once_with("reviewer")
        with patch.object(roundloop.gitcall, "fetch", side_effect=AssertionError("fetched")):
            roundloop.rebase_for_review(lp)

    def test_a_pending_review_no_reviewer_began_parks_as_it_resumes(self):
        review, park = self.rounds(review_pending={"round": 1, "summary": "", "reason": ""})[:2]
        self.assertEqual((park.back_round, review.called), (1, False))

    def test_a_change_its_target_marks_checks_only_is_landed_with_no_park(self):
        # decided once: a mark the target drops meanwhile opens no review on the fallback marks
        with patch.object(transitions, "checks_only", Mock(side_effect=[True, False])), \
                patch.multiple(roundloop.gitcall, commit_identity=lambda wt: {},
                               git_out=lambda *_: (0, "")):
            self.assertEqual(self.unparked(scratch=False), 0)

    def test_a_fix_reaching_past_checks_only_paths_opens_its_review(self):
        # the mark an earlier round left would land this one unreviewed
        with patch.object(transitions, "checks_only", return_value=False), \
                patch.multiple(roundloop.gitcall, commit_identity=lambda wt: {},
                               git_out=lambda *_: (0, "")):
            review, _, saved, _ = self.rounds(scratch=False, back_round=1, checks_only=True)
        self.assertEqual(review.call_count, 1)
        self.assertNotIn("checks_only", saved[-1])

    def test_a_round_its_fix_park_took_is_reviewed_with_no_park(self):
        self.assertEqual(self.unparked(back_round=1), 1)

    def test_a_review_already_open_is_continued_with_no_park(self):
        review, park = self.rounds(step="reviewer")[:2]
        self.assertEqual((park, review.call_count), (None, 1))


if __name__ == "__main__":
    unittest.main()
