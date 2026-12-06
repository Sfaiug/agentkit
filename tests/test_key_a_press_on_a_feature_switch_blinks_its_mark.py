"""A press on a feature switch that changes it blinks its mark's cell once the project's `set`
answers, while the clock stands: Space on `Dark mode` under `you`, and a click on `Beta search`
under `everyone` with the highlight on `everyone`, those cells on the accent and all else as the
screen last drew it.  Past motion.FADE, the screen matches one opened afresh on that home at rest,
the mark flipped (the owner, 12 and 28 Nov 2026); presses that change nothing are held in
tests/test_a_press_that_changes_nothing_blinks_nothing.py and
tests/test_key_a_refused_feature_switch_flashes_nothing.py.
Black-box: on tests/test_key_features_screen.py's home and command in tmux, clock in AK_MOTION_CLOCK."""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
import test_key_a_press_that_changes_a_value_flashes as value_flashes
import test_key_features_screen as features_screen


def background(cell):
    """`cell`'s background SGR parameter, or None."""
    return next((part for part in cell[1] if part.startswith("48;")), None)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressOnAFeatureSwitchBlinksItsMark(unittest.TestCase):
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks

    @classmethod
    def setUpClass(cls):
        features_screen.FeaturesScreen.setUpClass.__func__(cls)

    def setUp(self):
        features_screen.FeaturesScreen.setUp(self)
        self.clock = self.home.root / "clock"
        self.at(1000)

    def opened(self):
        """ACME's switches in a true-colour terminal on the held clock, once drawn."""
        term = features_screen.FeaturesScreen.menu(
            self, COLORTERM="truecolor", AK_MOTION_CLOCK=str(self.clock))
        term.keys("k")
        features_screen.steady(term, "› ACME")
        term.keys("Enter")
        term.wait("esc back")
        return term

    def settled(self, term=None):
        """The switches screen at rest, the clock moved past every fade: its header whole, its
        rule still, and alike in two looks running."""
        self.at(self.now + 1)
        was = None
        while (rows := self.shows(
            lambda rows: "agentkit · ACME " in plain(rows[0])
            and "Dark mode" in "\n".join(map(plain, rows))
            and len({look for _, look in rows[1]}) == 1, term)) != was:
            was = time.sleep(0.2) or rows
        return rows

    def lit(self, row, cells):
        """Whether every cell of `cells` on `row` stands off the screen's plain background."""
        return all(background(cell) != self.plain_bg for cell in row[cells.start:cells.stop])

    def past(self, row, cells, move=()):
        """End the blink on `row` and wait until the screen matches one opened afresh on this home
        at rest (moved by `move` to the same cell), the mark flipped."""
        self.shows(lambda rows: self.at(self.now + 0.5) or all(
            self.accent not in look for _, look in rows[row]))
        self.shows(lambda rows: "●" in plain(rows[row])[cells.start:cells.stop])
        fresh = self.opened()
        if move:
            fresh.keys(*move)
            self.shows(lambda rows: plain(rows[row]).startswith("›")
                       and self.lit(rows[row], cells), fresh)
        target = self.settled(fresh)
        self.assertTrue(all(background(cell) == self.selection
                            for cell in target[row][cells.start:cells.stop]))
        return self.shows(lambda rows: rows == target)

    def test_a_flipped_switch_blinks_its_mark_once_the_set_answers(self):
        self.term = self.opened()
        first = self.settled()
        mark = next(row[0][1] for row in first if plain(row).startswith("›"))
        self.accent = next("48" + part[2:] for part in mark if part.startswith("38;"))
        head = plain(first[2])
        you = range(head.index("you"), head.index("you") + len("you"))
        everyone = range(head.index("everyone"), head.index("everyone") + len("everyone"))
        dark = next(n for n, row in enumerate(first) if "Dark mode" in plain(row))
        beta = next(n for n, row in enumerate(first) if "Beta search" in plain(row))
        self.selection = background(first[dark][you.start])
        self.plain_bg = background(first[dark][everyone.start])
        self.assertNotEqual(self.selection, self.plain_bg)

        hold = self.home.write("acme-features/hold", "")
        self.term.keys("Space")
        self.shows(lambda _: ["set", "dark", "you", "on"] in features_screen.FeaturesScreen.calls(
            self))
        hold.unlink()
        self.blinks(first, dark, you)
        after = self.past(dark, you)
        self.assertNotEqual(plain(after[dark]), plain(first[dark]))

        self.term.keys("Right")
        self.shows(lambda rows: self.lit(rows[dark], everyone))
        before = self.settled()
        self.assertTrue(all(background(cell) == self.selection
                            for cell in before[dark][everyone.start:everyone.stop]))
        hold = self.home.write("acme-features/hold", "")
        col = plain(before[beta]).index("○", everyone.start) + 1
        self.term.type(f"\x1b[<0;{col};{beta + 1}M\x1b[<0;{col};{beta + 1}m")
        waiting = None
        while (rows := self.shows(
            lambda rows: plain(rows[beta]).startswith("›")
            and ["set", "beta", "everyone", "on"] in features_screen.FeaturesScreen.calls(self)
        )) != waiting:
            waiting = time.sleep(0.05) or rows
        hold.unlink()
        self.blinks(waiting, beta, everyone)
        after = self.past(beta, everyone, ("Down", "Right"))
        self.assertNotEqual(plain(after[beta]), plain(before[beta]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
