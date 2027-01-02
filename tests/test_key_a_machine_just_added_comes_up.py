"""A machine just added on `c` → Machines comes up where it lands, by itself
(tests/test_key_a_machine_added_comes_up_by_itself.py); Esc or a refused add leaves the page as it
was.  The owner, 24 Nov 2026: a new row comes up, on every list.

Black-box: `AK_BIN` on the home, fake ssh and helpers of tests/test_key_a_machine_is_added_on_c.py
in colour, its motion clock held through `AK_MOTION_CLOCK`.  A clock never moved once the field
opens is enough: on the draw that takes the field off, a row coming up is in the background's ink,
as the add that answers shows, and a page drawn as it is has every row at rest.
"""

from pathlib import Path
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain, settled
from fixtures.akterm import Terminal
import test_key_a_machine_is_added_on_c as added

FADE, PAST = 0.15, 10.0         # motion.FADE, and seconds past whatever moves
NEW, REFUSED, LIT = added.ANSWERING[0], "acme@acme-box.example", f"› {added.ADD}"
SAID = f"{REFUSED} did not answer: {REFUSED}: Permission denied (publickey)."


def inked(cell):
    """A cell's ink and the background it stands on, each (R, G, B)."""
    parts = {part[:2]: tuple(map(int, part.split(";")[2:])) for part in cell[1]
             if part[:5] in ("38;2;", "48;2;")}
    return parts["38"], parts["48"]


def row_of(rows, text):
    return next(number for number, line in enumerate(rows) if text in plain(line))


def kept(screen):
    """What time leaves of a page as it is, its rows and its key line."""
    keys = [line for line in screen if plain(line).strip()][-1]
    return [*screen[1:row_of(screen, added.ADD) + 1], keys]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineJustAddedComesUp(unittest.TestCase):
    add, leave = added.AMachineIsAdded.add, added.AMachineIsAdded.leave

    def setUp(self):
        # the home's own setUp, its terminal in colour (no NO_COLOR) on the key's clock, which each
        # look at the screen moves a second on, past whatever comes up, as time would; held after
        def coloured(home, *args, env, **kw):
            self.at(1000.0)
            term = Terminal(home, *args, **kw, env={"COLORTERM": "truecolor",
                                                    "AK_MOTION_CLOCK": str(home.root / "clock")})
            read = term.screen
            term.screen = lambda *args, **kw: self.at(self.now + 1) or read(*args, **kw)
            return term
        with mock.patch.object(added, "Terminal", coloured):
            added.AMachineIsAdded.setUp(self)
        del self.term.screen
        self.at(self.now + PAST)        # the highlight's move onto `+ add a machine` over
        self.before = settled(self.term, LIT)

    def at(self, seconds):
        """ak's motion at `seconds` from now on, its clock's file swapped whole."""
        self.now, new = seconds, self.home.root / "clock.new"
        new.write_text(repr(seconds))
        new.replace(self.home.root / "clock")

    def when(self, test, bound=30):
        """The screen's looks once `test` of them holds: a page coming up draws by itself."""
        deadline = time.monotonic() + bound
        while not test(rows := looks(self.term.screen(colours=True))):
            self.assertLess(time.monotonic(), deadline, self.term.screen())
            time.sleep(0.05)
        return rows

    def test_the_machine_added_comes_up_and_then_is_the_page_opened_afresh(self):
        self.add(NEW, f"{NEW} {added.SIZE}")
        first = settled(self.term, NEW)
        row = row_of(first, NEW)
        self.assertTrue(all(ink == back for ink, back in map(inked, first[row])), "drawn as it is")
        self.at(self.now + FADE / 2)
        mid = self.when(lambda rows: len(rows) > row and all(
            ink != back for ink, back in map(inked, rows[row])))
        self.at(self.now + PAST)
        self.when(lambda rows: len(rows) > row and all(
            cell != was for cell, was in zip(rows[row], mid[row])))
        past = settled(self.term, f"› {NEW}")
        # the rows that were there stood at rest; the new row alone came up
        for text in ("this one", added.ADD):
            self.assertEqual(first[row_of(past, text)], past[row_of(past, text)], text)
        # its resting characters throughout, half way in an ink between rest's and the background's
        self.assertEqual({plain(first[row]), plain(mid[row])}, {plain(past[row])})
        for (ink, back), (rest, _) in zip(map(inked, mid[row]), map(inked, past[row])):
            self.assertTrue(ink not in (rest, back) and all(
                min(one) <= own <= max(one) for own, *one in zip(ink, rest, back)), (ink, rest))
        self.term.keys("Escape")
        self.term.wait("esc leave")
        self.term.keys("c", "Tab")
        self.term.wait(added.ADD)
        self.term.keys("Down")          # past this one onto the new machine, where the add left it
        self.term.wait(f"› {NEW}")
        self.at(self.now + PAST)
        self.assertEqual(kept(settled(self.term, f"› {NEW}")), kept(past))
        self.leave()

    def test_left_with_esc_or_refused_the_page_stands_as_it_was(self):
        home, end = row_of(self.before, "this one"), row_of(self.before, LIT)
        # at rest, not in the background's ink: a page coming up cannot match it
        self.assertTrue(all(ink != back for ink, back in map(inked, self.before[home])))
        self.term.keys("Enter", "Enter")
        self.term.wait("⏎ save")
        self.term.keys("Escape", "Escape")      # the field, then the line it is typed in
        self.term.wait(LIT)
        self.at(self.now + PAST)                # the highlight's move back onto it over
        self.assertEqual(kept(settled(self.term, LIT)), kept(self.before))
        self.add(REFUSED, SAID)
        self.assertEqual(settled(self.term, "Permission denied")[1:end], self.before[1:end])
        self.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
