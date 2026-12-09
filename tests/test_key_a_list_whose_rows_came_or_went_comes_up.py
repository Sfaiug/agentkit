"""A row that came to a list comes up by itself -- a feature
(tests/test_key_a_feature_arriving_alone_comes_up_by_itself.py); a refresh with the same rows, an
Esc back or a batch -- several rows come or gone at once -- draws it as it is.  The owner, 24 Nov
2026: a removed row fades out and a new one comes up, on every list; 6 Dec 2026: "a batch lands at
once".

Black-box: `AK_BIN` in colour on the held `AK_MOTION_CLOCK` of
tests/test_key_a_machine_just_added_comes_up.py, over tests/test_key_features_screen.py's home and
features command.  A clock never moved after the change tells them apart: a row coming up is in
the background's ink on its first draw, and one drawn as it is at rest.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_machine_just_added_comes_up as machines
import test_key_features_screen as features_screen

ADDED = {"id": "fast", "name": "Fast mode", "you": False, "everyone": False}


class ComesUp:
    at = machines.AMachineJustAddedComesUp.at
    when = machines.AMachineJustAddedComesUp.when

    def comes_up(self, first, *texts, rest=machines.PAST, stood=lambda screen: None):
        """Each of `texts`' rows in `first` starts in the background's ink, is half way at
        FADE/2, and settles at rest after `rest` seconds, what `stood` reads of the screen half
        way as it was in `first`; returns the settled screen."""
        rows = [machines.row_of(first, text) for text in texts]

        def lines(screen):
            return [screen[row] for row in rows] if len(screen) > max(rows) else []

        def cells(screen):
            return [cell for line in lines(screen) for cell in line]
        self.assertTrue(all(ink == back for ink, back in map(machines.inked, cells(first))),
                        "drawn as it is")
        self.at(self.now + machines.FADE / 2)
        mid = self.when(lambda screen: lines(screen) and all(
            ink != back for ink, back in map(machines.inked, cells(screen))))
        self.assertEqual(stood(mid), stood(first))
        self.at(self.now + rest)
        self.when(lambda screen: lines(screen) and all(
            cell != was for cell, was in zip(cells(screen), cells(mid))))
        past = settled(self.term, lambda screen: all(text in screen for text in texts))
        shown = list(map(plain, lines(past)))
        self.assertEqual(list(map(plain, lines(first))), shown)
        self.assertEqual(list(map(plain, lines(mid))), shown)
        for (ink, back), (done, _) in zip(map(machines.inked, cells(mid)),
                                          map(machines.inked, cells(past))):
            self.assertTrue(ink not in (done, back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, done, back)), (ink, done))
        return past


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class FeaturesListComesUp(ComesUp, unittest.TestCase):
    leave = features_screen.FeaturesScreen.leave

    @classmethod
    def setUpClass(cls):
        features_screen.FeaturesScreen.setUpClass.__func__(cls)

    def setUp(self):
        features_screen.FeaturesScreen.setUp(self)
        self.at(1000.0)
        self.term = features_screen.FeaturesScreen.menu(
            self, COLORTERM="truecolor", AK_MOTION_CLOCK=str(self.home.root / "clock"))
        self.term.keys("k")
        features_screen.steady(self.term, "› ACME")
        self.term.keys("Enter")
        self.term.wait("esc back")
        self.at(self.now + 1)               # past FADE, short of TICK: at rest before any re-list
        self.before = settled(self.term, "agentkit · ACME ")
        dark = machines.row_of(self.before, "Dark mode")
        self.assertTrue(all(ink != back for ink, back in map(machines.inked, self.before[dark])))

    def test_a_row_added_comes_up_and_the_same_rows_or_a_batch_stay_at_rest(self):
        self.home.write("acme-features/features.json", [*features_screen.ROWS, ADDED])
        self.at(self.now + machines.PAST)   # past TICK: the screen asks `list` again and holds
        first = settled(self.term, "Fast mode")
        past = self.comes_up(first, "Fast mode", rest=1)

        # the same feature ids in order (one renamed so the test waits for that answer's draw)
        self.home.write("acme-features/features.json",
                        [*features_screen.ROWS, {**ADDED, "name": "Fast lane"}])
        self.at(self.now + machines.PAST)
        again = settled(self.term, "Fast lane")
        row = machines.row_of(again, "Fast lane")
        self.assertEqual(again[1:row], past[1:row])
        self.assertEqual(again[row + 1:], past[row + 1:])
        self.assertEqual([look for _, look in again[row]], [look for _, look in past[row]])

        # two rows gone at once land at once: one gone alone fades out where it stood instead
        self.home.write("acme-features/features.json", features_screen.ROWS[:-1])
        self.at(self.now + machines.PAST)
        gone = settled(self.term, lambda screen: "Dark mode" in screen
                       and "Fast lane" not in screen and "Locked" not in screen)
        self.assertTrue(all(ink != back for ink, back in map(
            machines.inked, gone[machines.row_of(gone, "Dark mode")])), "drawn anew")
        self.leave(self.term, "2 hidden features")


if __name__ == "__main__":
    unittest.main(verbosity=2)
