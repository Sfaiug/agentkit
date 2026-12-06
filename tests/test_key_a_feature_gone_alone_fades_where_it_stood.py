"""A feature gone alone from the features screen fades out where it stood, then the list without it
is drawn as it is, not anew; two gone at once, or one beside a feature changed, land at once.  The
owner, 24 and 28 Nov 2026: a removed row fades out when nothing else in the list changes at that
moment; 6 Dec 2026: "a batch lands at once".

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

    def _watch(self):
        """Start capturing every synchronized update the terminal writes from here on."""
        raw = self.home.root / "raw"
        raw.write_bytes(b"")
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{raw}", server=SERVER)
        return raw

    def _fading(self, raw, name, other, since=0):
        """Whether an update since byte `since` wrote `name`'s row without `other`'s."""
        return any(name in update and other not in update for update in (
            CSI.sub("", update) for update in UPDATE.findall(
                raw.read_bytes()[since:].decode("utf-8", "replace"))))

    def _assert_faded(self, mid_row, before_row, screen_back):
        self.assertEqual(plain(mid_row), plain(before_row))
        for (char, now_look), (_, rest_look) in zip(mid_row, before_row):
            if char == " ":
                continue
            ink, _ = machines.inked((char, now_look))
            rest, _ = machines.inked((char, rest_look))
            self.assertTrue(ink not in (rest, screen_back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, rest, screen_back)),
                (char, ink, rest, screen_back))

    def test_one_feature_gone_fades_out_where_it_stood_then_draws_at_rest(self):
        dark = machines.row_of(self.before, "Dark mode")
        beta = machines.row_of(self.before, "Beta search")
        fixed = machines.row_of(self.before, "Locked")
        screen_back = machines.inked(self.before[dark][0])[1]
        raw = self._watch()

        self.home.write("acme-features/features.json",
                        [features_screen.ROWS[0], features_screen.ROWS[2]])
        asked = self.now + machines.PAST
        self.at(asked)
        self.term.wait(lambda screen: self._fading(raw, "Beta search", "Dark mode")
                       or "Beta search" not in screen)
        self.assertTrue(self._fading(raw, "Beta search", "Dark mode"),
                        "removed feature never faded out")

        self.at(asked + LEAVES / 2)
        mid = self.when(lambda rows: len(rows) > beta and rows[beta] != self.before[beta])
        self._assert_faded(mid[beta], self.before[beta], screen_back)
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

        # removing the highlighted feature too: its replacement highlight is at rest on first draw
        since = raw.stat().st_size
        self.home.write("acme-features/features.json", [features_screen.ROWS[2]])
        asked = self.now + machines.PAST
        self.at(asked)
        self.term.wait(lambda screen: self._fading(raw, "Dark mode", "Locked", since)
                       or "Dark mode" not in screen)
        self.assertTrue(self._fading(raw, "Dark mode", "Locked", since),
                        "highlighted removed feature never faded out")
        self.at(asked + LEAVES / 2)
        mid = self.when(lambda rows: len(rows) > dark and rows[dark] != later[dark])
        self._assert_faded(mid[dark], later[dark], screen_back)
        self.assertEqual(mid[beta], later[beta])

        self.at(asked + LEAVES + 0.05)
        sole = settled(self.term, lambda screen: "Locked" in screen and "Dark mode" not in screen)
        self.assertEqual(machines.row_of(sole, "Locked"), dark)
        self.assertTrue(all(ink != back for ink, back in map(machines.inked, sole[dark])))
        self.at(self.now + 1)
        rested = settled(self.term, "Locked")
        self.assertEqual(sole[1:], rested[1:])
        self.leave(self.term, "1 hidden feature")

    def _at_rest(self, first, name):
        """`name`'s row as `first` drew it on the held clock is at rest: it reads the same once
        the clock has moved past whatever moves -- a row or page coming up, a mark filling."""
        row = machines.row_of(first, name)
        self.at(self.now + 1)
        self.assertEqual(settled(self.term, name)[row], first[row], f"{name} was still moving")

    def test_two_features_gone_at_once_land_at_once(self):
        self.home.write("acme-features/features.json", [features_screen.ROWS[0]])
        self.at(self.now + machines.PAST)
        first = settled(self.term, lambda screen: "Dark mode" in screen
                        and "Beta search" not in screen and "Locked" not in screen)
        self._at_rest(first, "Dark mode")
        self.leave(self.term, "1 hidden feature")

    def test_a_removal_with_a_surviving_feature_changed_lands_at_once(self):
        raw = self._watch()
        # Dark mode turned on for you as Beta search goes: its mark drawn on, not filling
        self.home.write("acme-features/features.json",
                        [{**features_screen.ROWS[0], "you": True}, features_screen.ROWS[2]])

        def landed(screen):
            return ("Beta search" not in screen
                    and "●" in features_screen.row(screen, "Dark mode"))
        self.at(self.now + machines.PAST)
        self.term.wait(lambda screen: self._fading(raw, "Beta search", "Dark mode")
                       or landed(screen))
        self.assertFalse(self._fading(raw, "Beta search", "Dark mode"),
                         "removed feature faded despite a surviving feature changing")
        self._at_rest(settled(self.term, landed), "Dark mode")
        self.leave(self.term, "2 hidden features")


if __name__ == "__main__":
    unittest.main(verbosity=2)
