"""A company added on the company list comes up where it lands, by itself, in FADE: its row with
its models; the header, the rule and every company that was listed are drawn as they are at rest
from the first draw back, the highlight on the company added, and past FADE the list is the one
opened afresh; with another company come or gone meanwhile, a batch, or after Esc, the list back
lands at once.
The owner, 24 Nov 2026: "a removed row fades out and a new one comes up, on every list"; 6 Dec
2026: "A single change animates and a batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in colour on the held `AK_MOTION_CLOCK`, over the boards, home and helpers of
tests/test_key_a_list_whose_rows_came_or_went_comes_up.py's company case.  A clock never moved
since `a` tells a row coming up by itself from a list coming up anew, whose header writes itself
out again and whose companies start in the background's ink.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import settled
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
from test_key_a_machine_added_comes_up_by_itself import timeless, without
import test_key_models_company_list as company_list

LIT = "› Dyne"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACompanyAddedComesUpByItself(list_comes_up.ComesUp, company_list.Opened):
    menu = list_comes_up.CompanyListComesUp.menu
    setUp = list_comes_up.CompanyListComesUp.setUp

    def test_its_row_comes_up_and_the_companies_that_were_there_stand(self):
        self.term.keys("a")
        self.whole(self.term, last=company_list.ADD_KEYS)
        self.term.keys("Enter")
        # the clock held since `a`: the screen the list back rests on is its first draw
        first = settled(self.term, lambda screen: LIT in screen and company_list.KEYS in screen)
        row = machines.row_of(first, "Dyne")

        def stood(screen):
            return without(screen, [row])
        past = self.comes_up(first, "Dyne", stood=stood)
        self.assertEqual(stood(first), stood(past), "the list came up anew")

        self.term.keys("Escape")
        self.term.wait("p models")
        self.term.keys("p")
        self.whole(self.term)
        self.term.keys("Down", "Down")      # past Acme and Crux, where the add left it
        self.term.wait(LIT)
        self.at(self.now + machines.PAST)
        self.assertEqual(timeless(settled(self.term, LIT)), timeless(past))

    def score(self, release, values):
        """`release`'s scores in the stored lineup set to `values`, a release without any not
        listed; what they were."""
        stored = self.home.path / ".agentkit/state/matrix.json"
        held = json.loads(stored.read_text())
        row = next(row for row in held["matrix"]["lineup"] if row["release"] == release)
        was, row["values"] = row["values"], values
        self.home.write(".agentkit/state/matrix.json", held)
        return was

    def at_rest(self, screen, text):
        return all(ink != back for ink, back in map(
            machines.inked, screen[machines.row_of(screen, text)]))

    def test_with_another_company_gone_meanwhile_the_list_lands_at_once(self):
        self.term.keys("a")
        self.whole(self.term, last=company_list.ADD_KEYS)
        self.score("crux-2", {})            # Crux's only release: Crux leaves the list
        self.term.keys("Enter")
        first = settled(self.term, lambda screen: LIT in screen and "Crux 2" not in screen
                        and company_list.KEYS in screen)
        self.assertTrue(self.at_rest(first, "Dyne"), "Dyne came up in a batch")

    def test_esc_with_another_company_arriving_meanwhile_leaves_the_list_at_rest(self):
        scores = self.score("crux-2", {})
        self.term.keys("Right")             # the list drawn again, without Crux
        self.term.wait(lambda screen: "Crux 2" not in screen)
        self.term.keys("a")
        self.whole(self.term, last=company_list.ADD_KEYS)
        self.score("crux-2", scores)        # Crux arrives alone, but nothing was added
        self.term.keys("Escape")
        first = settled(self.term, lambda screen: "Crux 2" in screen
                        and company_list.KEYS in screen)
        self.assertTrue(self.at_rest(first, "Crux 2"), "Crux came up though nothing was added")

if __name__ == "__main__":
    unittest.main(verbosity=2)
