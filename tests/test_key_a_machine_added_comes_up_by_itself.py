"""One machine added on `c` → Machines comes up where it lands, by itself, in `motion.FADE`: its
row and whatever lines it brings with it; the header, the rule and every row that was there stand
at rest from the first draw back, the highlight where the page puts it, and past FADE the page is
the one Machines opened afresh on that home shows.  At 8 colours nothing moves.
The owner, 24 Nov 2026: "a removed row fades out and a new one comes up, on every list"; 6 Dec
2026: "A single change animates and a batch lands at once ... It works the same way on every list."

Black-box: `AK_BIN` in colour on a held `AK_MOTION_CLOCK`, over the home, fake ssh and helpers of
tests/test_key_a_machine_just_added_comes_up.py, on a home with one machine listed already.  A
clock never moved since the field opened tells a row coming up by itself from a page coming up
anew, whose header writes itself out again and whose existing rows start in the background's ink.
"""

from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_machine_just_added_comes_up as machines

added = machines.added
FIRST = added.ANSWERING[0]
SECOND, SECOND_LABEL = added.ANSWERING[1], "acme-mini"


def timeless(screen):
    """The screen's looks but the header's time, HH:MM at its end, which the wall clock moves."""
    return [screen[0][:len(plain(screen[0]).rstrip()) - len("HH:MM")], *screen[1:]]


def without(screen, rows):
    """Every row of `timeless(screen)` but the indices in `rows`."""
    kept = timeless(screen)
    return [line for number, line in enumerate(kept) if number not in rows]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineAddedComesUpByItself(unittest.TestCase):
    add, leave = machines.AMachineJustAddedComesUp.add, machines.AMachineJustAddedComesUp.leave
    at, when = machines.AMachineJustAddedComesUp.at, machines.AMachineJustAddedComesUp.when

    def open_with_one(self, *, size=None, env=None):
        """Machines up on a home with `FIRST` already listed and settled, highlight on `LIT`."""
        real = machines.Terminal

        def terminal(home, *args, env=None, **kw):
            if size is not None:
                kw["size"] = size
            return real(home, *args, **kw, env={**(env or {}), **(extra or {})})

        extra = env
        with mock.patch.object(machines, "Terminal", terminal):
            machines.AMachineJustAddedComesUp.setUp(self)
        self.add(FIRST, f"{FIRST} {added.SIZE}")
        self.at(self.now + machines.PAST)
        if not env:
            self.when(lambda rows: all(
                ink != back
                for row in range(machines.row_of(rows, FIRST), machines.row_of(rows, machines.LIT))
                for ink, back in map(machines.inked, rows[row])))
        settled(self.term, machines.LIT)

    def afresh(self):
        """Machines opened afresh on this home, highlight settled on `LIT` past the three rows."""
        self.term.keys("Escape")
        self.term.wait(lambda screen: "› Machines" in screen and added.ADD not in screen)
        self.term.keys("Enter")
        self.term.wait(added.ADD)
        self.term.keys("Down", "Down", "Down")   # past this one, FIRST and SECOND
        self.term.wait(machines.LIT)
        self.at(self.now + machines.PAST)
        return settled(self.term, machines.LIT)

    def assert_comes_up_by_itself(self, *, min_lines=1):
        self.add(SECOND, f"{SECOND_LABEL} {added.SIZE}")
        first = settled(self.term, SECOND_LABEL)
        start = machines.row_of(first, SECOND_LABEL)
        end = machines.row_of(first, machines.LIT)
        new_rows = range(start, end)
        self.assertGreaterEqual(len(new_rows), min_lines)

        def cells(screen):
            return [cell for row in new_rows for cell in screen[row]]

        # on the first draw back, the new machine's row is in the background's ink
        self.assertTrue(all(ink == back for ink, back in map(machines.inked, cells(first))),
                        "new machine drawn as it is")
        self.at(self.now + machines.FADE / 2)
        mid = self.when(lambda rows: len(rows) >= end and all(
            ink != back for ink, back in map(machines.inked, cells(rows))))
        self.at(self.now + machines.PAST)
        self.when(lambda rows: len(rows) >= end and all(
            cell != was for cell, was in zip(cells(rows), cells(mid))))
        past = settled(self.term, machines.LIT)

        # header, rule, every row that was there and `+ add a machine` stood at rest throughout
        self.assertEqual(without(first, new_rows), without(past, new_rows),
                         "existing page did not stand at rest on first draw back")
        self.assertEqual(without(mid, new_rows), without(past, new_rows),
                         "existing page moved half way through fade")
        # the new row alone kept its resting text and moved between background and rest at FADE/2
        for row in new_rows:
            self.assertEqual({plain(first[row]), plain(mid[row])}, {plain(past[row])})
        for (ink, back), (rest, _) in zip(map(machines.inked, cells(mid)),
                                          map(machines.inked, cells(past))):
            self.assertTrue(ink not in (rest, back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, rest, back)), (ink, rest))
        # past FADE, the page matches Machines opened afresh
        self.assertEqual(timeless(self.afresh()), timeless(past))

    def test_one_machine_added_comes_up_by_itself(self):
        self.open_with_one()
        self.assert_comes_up_by_itself()
        self.leave()

    def test_a_wrapped_machine_row_brings_all_its_lines_up_by_itself(self):
        self.open_with_one(size=(60, 40))
        self.assert_comes_up_by_itself(min_lines=2)
        self.leave()

    def test_at_eight_colours_nothing_moves(self):
        self.open_with_one(env={"TERM": "xterm", "COLORTERM": ""})
        self.add(SECOND, f"{SECOND_LABEL} {added.SIZE}")
        first = settled(self.term, SECOND_LABEL)
        self.assertEqual(timeless(self.afresh()), timeless(first))
        self.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
