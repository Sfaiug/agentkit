"""A feature gone alone from the features screen fades out where it stood, then the list without it
is drawn as it is, not anew; two gone at once bring the screen up anew, as today.  The owner, 24
and 28 Nov 2026: a removed row fades out when nothing else in the list changes at that moment.

Black-box: `AK_BIN` in a true-colour terminal on the held `AK_MOTION_CLOCK`, over
tests/test_key_a_list_whose_rows_came_or_went_comes_up.py's features home and command, judged as
that key judges.
"""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
from fixtures.akterm import SERVER
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
import test_key_features_screen as features_screen

LEAVES = 0.2                    # motion.LEAVES
UPDATE = re.compile(r"\x1b\[\?2026h(.*?)\x1b\[\?2026l", re.S)
CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AFeatureGoneAloneFadesWhereItStood(list_comes_up.ComesUp, unittest.TestCase):
    leave = list_comes_up.FeaturesListComesUp.leave

    @classmethod
    def setUpClass(cls):
        list_comes_up.FeaturesListComesUp.setUpClass.__func__(cls)

    def setUp(self):
        list_comes_up.FeaturesListComesUp.setUp(self)

    def test_one_feature_gone_fades_out_where_it_stood_then_draws_at_rest(self):
        dark = machines.row_of(self.before, "Dark mode")
        beta = machines.row_of(self.before, "Beta search")
        fixed = machines.row_of(self.before, "Locked")
        raw = self.home.root / "raw"
        raw.write_bytes(b"")
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{raw}", server=SERVER)

        self.home.write("acme-features/features.json",
                        [features_screen.ROWS[0], features_screen.ROWS[2]])
        asked = self.now + machines.PAST
        self.at(asked)

        def begun():
            return any("Beta search" in update and "Dark mode" not in update for update in (
                CSI.sub("", update) for update in UPDATE.findall(
                    raw.read_bytes().decode("utf-8", "replace"))))

        self.term.wait(lambda screen: begun() or "Beta search" not in screen)
        self.assertTrue(begun(), "removed feature never faded out")

        self.at(asked + LEAVES / 2)
        mid = self.when(lambda rows: len(rows) > beta and rows[beta] != self.before[beta])
        self.assertEqual(plain(mid[beta]), plain(self.before[beta]))
        for (char, now_look), (_, rest_look) in zip(mid[beta], self.before[beta]):
            if char == " ":
                continue
            ink, back = machines.inked((char, now_look))
            rest, _ = machines.inked((char, rest_look))
            self.assertTrue(ink not in (rest, back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, rest, back)),
                (char, ink, rest, back))
        self.assertEqual(mid[dark], self.before[dark])
        self.assertEqual(mid[fixed], self.before[fixed])

        self.at(asked + LEAVES + 0.05)
        after = settled(self.term, lambda screen: "Dark mode" in screen and "Locked" in screen
                        and "Beta search" not in screen)
        self.assertEqual(machines.row_of(after, "Dark mode"), dark)
        self.assertEqual(machines.row_of(after, "Locked"), beta)
        for row in (dark, beta):
            self.assertTrue(all(ink != back for ink, back in map(machines.inked, after[row])),
                            f"row {row} came up instead of drawing at rest")
        self.at(self.now + 1)               # past FADE, short of TICK: already at rest on first draw
        later = settled(self.term, "Locked")
        self.assertEqual(after[1:], later[1:])
        self.leave(self.term, "2 hidden features")

    def test_two_features_gone_at_once_bring_the_screen_up_anew(self):
        self.home.write("acme-features/features.json", [features_screen.ROWS[0]])
        self.at(self.now + machines.PAST)
        first = settled(self.term, lambda screen: "Dark mode" in screen
                        and "Beta search" not in screen and "Locked" not in screen)
        self.comes_up(first, "Dark mode", rest=1)
        self.leave(self.term, "1 hidden feature")


if __name__ == "__main__":
    unittest.main(verbosity=2)
