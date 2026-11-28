"""A machine just added on `c` → Machines comes up as the page does when `c` opens it; Esc or a
refused add leaves the page standing as it was.

The owner, 24 Nov 2026: a removed row fades out and a new one comes up, on every list, Machines
among them.  Black-box: the program `AK_BIN` names, on the home, fake ssh and helpers of
tests/test_key_a_machine_is_added_on_c.py, in colour, the motion clock held through
`AK_MOTION_CLOCK`, the screen read as tmux holds it with its colours (tests/fixtures/aklooks.py).
The clock never moves while the field is out, and needs to: the draw that takes the field off
the screen is the page's first on its clock, and a page coming up draws its rows there in the
background's ink, as the add that answers shows, where a page drawn as it is draws them at rest.
So Esc and a refused add, read on that unmoved clock, pass on a page at rest and fail on one
coming up.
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

FADE = 0.15                     # motion.FADE
PAST = 10.0                     # seconds past whatever moves
HOME, NEW, REFUSED = "this one", added.ANSWERING[0], "acme@acme-box.example"
LIT = f"› {added.ADD}"
ADDED = f"{NEW} {added.SIZE}"
SAID = f"{REFUSED} did not answer: {REFUSED}: Permission denied (publickey)."


def words(text):
    return " ".join(text.split())


def inked(cell):
    """A cell's ink and the background it stands on, each (R, G, B)."""
    parts = {part[:2]: tuple(map(int, part.split(";")[2:])) for part in cell[1]
             if part[:5] in ("38;2;", "48;2;")}
    return parts["38"], parts["48"]


def row_of(rows, text):
    """The first line of `rows` that reads `text`, its spacing aside."""
    return next(number for number, line in enumerate(rows) if text in words(plain(line)))


def timeless(rows):
    """`rows` but the wall clock's `HH:MM` closing the header."""
    return [rows[0][:-5], *rows[1:]]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMachineJustAddedComesUp(unittest.TestCase):
    add, leave = added.AMachineIsAdded.add, added.AMachineIsAdded.leave

    def setUp(self):
        # the home's own setUp, its terminal in colour on the key's clock, which each look at the
        # screen moves a second on, past whatever comes up, as time would; held from then on
        def coloured(home, *args, env, **kw):
            self.clock = home.root / "clock"
            self.at(1000.0)
            term = Terminal(home, *args, **kw, env={"COLORTERM": "truecolor",
                                                    "AK_MOTION_CLOCK": str(self.clock)})
            read = term.screen

            def screen(*args, **kw):
                self.at(self.now + 1)
                return read(*args, **kw)
            term.screen = screen
            return term
        with mock.patch.object(added, "Terminal", coloured):
            added.AMachineIsAdded.setUp(self)
        del self.term.screen
        self.at(self.now + PAST)        # the highlight come onto `+ add a machine`
        self.before = settled(self.term, LIT)

    def at(self, seconds):
        """ak's motion at `seconds` from now on, its clock's file swapped whole."""
        self.now, new = seconds, self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def when(self, test, bound=30):
        """The screen's looks once `test` of them holds: a page coming up draws by itself."""
        deadline = time.monotonic() + bound
        while not test(rows := looks(self.term.screen(colours=True))):
            self.assertLess(time.monotonic(), deadline, self.term.screen())
            time.sleep(0.05)
        return rows

    def test_the_machine_added_comes_up_and_then_is_the_page_opened_afresh(self):
        self.add(NEW, ADDED)
        first = settled(self.term, lambda screen: ADDED in words(screen))
        row = row_of(first, ADDED)
        self.at(self.now + FADE / 2)
        mid = self.when(lambda rows: len(rows) > row and all(
            ink != back for ink, back in map(inked, rows[row])))
        self.at(self.now + PAST)
        self.when(lambda rows: len(rows) > row and all(
            cell != was for cell, was in zip(rows[row], mid[row])))
        past = settled(self.term, LIT)
        # its resting characters throughout, first in the background's ink, then between the two
        self.assertEqual({plain(first[row]), plain(mid[row])}, {plain(past[row])})
        for (first_ink, back), (ink, _), (rest, _) in zip(*(map(inked, moment[row])
                                                            for moment in (first, mid, past))):
            self.assertEqual(first_ink, back)
            self.assertNotIn(ink, (rest, back))
            self.assertTrue(all(min(one) <= own <= max(one) for own, *one in zip(ink, rest, back)),
                            (ink, rest, back))
        self.term.keys("Escape")
        self.term.wait(lambda screen: "› Machines" in screen and added.ADD not in screen)
        self.term.keys("Enter")
        self.term.wait(added.ADD)
        self.term.keys("Down", "Down")  # past this one and the new machine, where the add left it
        self.term.wait(LIT)
        self.at(self.now + PAST)
        self.assertEqual(timeless(settled(self.term, LIT)), timeless(past))
        self.leave()

    def test_left_with_esc_or_refused_the_page_stands_as_it_was(self):
        home, end = row_of(self.before, HOME), row_of(self.before, LIT)
        self.assertTrue(all(ink != back for ink, back in map(inked, self.before[home])))
        self.term.keys("Enter")
        self.term.wait("its ssh address")
        self.term.keys("Escape")
        escaped = settled(self.term, lambda screen: "its ssh address" not in screen
                          and LIT in screen)
        self.assertEqual(timeless(escaped), timeless(self.before))
        self.add(REFUSED, SAID)
        refused = settled(self.term, lambda screen: SAID in words(screen))
        self.assertEqual(refused[1:end + 1], self.before[1:end + 1])
        self.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
