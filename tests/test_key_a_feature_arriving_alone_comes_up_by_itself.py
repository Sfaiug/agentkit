"""One feature arriving alone in a project's `list` comes up where it lands, by itself, in FADE:
the header, the rule and every row that was there are drawn as they are at rest from the first
draw that has it, the highlight where it was, and past FADE the page is the one opened afresh.
The owner, 24 Nov 2026: "a removed row fades out and a new one comes up, on every list"; 6 Dec
2026: "A single change animates and a batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in colour on the held `AK_MOTION_CLOCK`, over the features home, command and
helpers of tests/test_key_a_list_whose_rows_came_or_went_comes_up.py.  A clock never moved after
the list lands tells a row coming up by itself from a page coming up anew, whose header writes
itself out again and whose rows start in the background's ink.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
import test_key_features_screen as features_screen

STOOD = [row["name"] for row in features_screen.ROWS]


def timeless(screen):
    """The screen's looks but the header's time, HH:MM at its end, which the wall clock moves."""
    return [screen[0][:len(plain(screen[0]).rstrip()) - len("HH:MM")], *screen[1:]]


def stood(screen):
    """The header, the rule, the column heads and each row that was there, found by its name."""
    return [*timeless(screen)[:3], *(screen[machines.row_of(screen, name)] for name in STOOD)]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AFeatureArrivingAloneComesUpByItself(list_comes_up.ComesUp, unittest.TestCase):
    leave = list_comes_up.FeaturesListComesUp.leave

    @classmethod
    def setUpClass(cls):
        list_comes_up.FeaturesListComesUp.setUpClass.__func__(cls)

    def setUp(self):
        list_comes_up.FeaturesListComesUp.setUp(self)

    def test_its_row_comes_up_and_the_rows_that_were_there_stand(self):
        # under Dark mode, highlighted: Beta search and Locked move down a row
        self.home.write("acme-features/features.json",
                        [features_screen.ROWS[0], list_comes_up.ADDED, *features_screen.ROWS[1:]])
        self.at(self.now + machines.PAST)   # past TICK: the screen asks `list` again and holds
        first = settled(self.term, "Fast mode")
        self.assertEqual(stood(first), stood(self.before), "the page came up anew")
        past = self.comes_up(first, "Fast mode", rest=1, stood=stood)
        self.assertEqual(stood(past), stood(self.before))

        self.term.keys("Escape")
        features_screen.steady(self.term, "› ACME")
        self.term.keys("Enter")
        self.term.wait("esc back")
        self.at(self.now + 1)               # past FADE, short of TICK
        self.assertEqual(timeless(settled(self.term, "Fast mode")), timeless(past))
        self.leave(self.term, "4 hidden features")


if __name__ == "__main__":
    unittest.main(verbosity=2)
