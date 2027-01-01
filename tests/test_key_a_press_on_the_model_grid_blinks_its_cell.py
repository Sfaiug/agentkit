"""A press on `c`'s model grid that changed what a cell shows blinks that cell while the clock
stands: Space on the second model's worker mark (off), and the xhigh of its effort's list, those
cells on the accent, their characters and all else as before.  Past motion.FADE and what moves
after, the grid matches one opened afresh at rest, the mark on and the effort ticked (the
owner, 28 Nov 2026); presses that change nothing are held in
tests/test_a_press_that_changes_nothing_blinks_nothing.py.
Black-box (tests/fixtures/akterm.py): each screen whole from tmux, the clock in AK_MOTION_CLOCK."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
from fixtures.akterm import Terminal
import test_key_a_press_that_changes_a_value_flashes as value_flashes

CATALOG = ("claude-fable-5-1\tFable 5.1\tlow medium high xhigh max\n"
           "claude-opus-5-5\tOpus 5.5\tlow medium high xhigh max\n")


def lit(row):
    """The column indices on `row` whose background stands off its plain background."""
    bg = lambda cell: next((part for part in cell[1] if part.startswith("48;")), None)
    return [col for col, cell in enumerate(row) if bg(cell) != bg(row[0])]


def cell_text(row):
    """The characters of `row`'s highlighted cell (`lit`)."""
    return "".join(row[col][0] for col in lit(row))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressOnTheModelGridBlinksItsCell(unittest.TestCase):
    opened = value_flashes.APressThatChangesAValueFlashes.opened
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past

    def terminal(self):
        """`c` opened from the start screen on the held clock, moved to `self.move` if set."""
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc leave")
        term.keys("c")
        term.wait("Version ")       # git's answer landed: whole screens are compared
        if getattr(self, "move", ()):
            term.keys(*self.move)
            self.shows(self.reached, term)
        return term

    def test_a_mark_and_an_effort_press_each_blink_their_cell(self):
        self.move = ()
        first = self.opened(models={"fable": "claude",
                                    "opus": {"harness": "claude", "effort": "high"}},
                            workers=["fable"])
        opus = next(n for n, row in enumerate(first) if "Opus 5.5" in plain(row))

        self.move = ("Down", "Right")
        self.term.keys(*self.move)
        self.shows(lambda rows: plain(rows[opus]).startswith("›") and "□" in cell_text(rows[opus]))
        before = self.settled()
        mark = lit(before[opus])
        self.assertIn("□", cell_text(before[opus]))

        self.reached = lambda rows: plain(rows[opus]).startswith("›") and "■" in cell_text(
            rows[opus])
        self.term.keys("Space")
        self.blinks(before, opus, mark)
        after = self.past(opus)
        self.assertIn("■", cell_text(after[opus]))

        self.move = ("Down", "Right", "Right", "Space", "Down")
        self.term.keys("Right", "Space", "Down")
        effort = opus + 5       # the fourth of its list, whose inside is the line's cell
        self.shows(lambda rows: "xhigh" in cell_text(rows[effort]))
        before = self.settled()
        self.assertIn("□", cell_text(before[effort]))
        inside = range(plain(before[effort]).index("│") + 1, plain(before[effort]).rindex("│"))

        self.reached = lambda rows: "■ xhigh" in cell_text(rows[effort])
        self.term.keys("Space")
        self.blinks(before, effort, inside)
        after = self.past(effort)
        self.assertIn("■ xhigh", cell_text(after[effort]))

    def test_a_model_taken_in_from_its_harness_s_list_blinks_its_line(self):
        self.move = ()
        self.opened()
        self.fakes["claude"].answer("models", CATALOG)
        self.move = ("Up", "Enter", "Down")
        self.term.keys(*self.move)
        # once the two models the harness lists are all of its list, no longer what it was held to
        on = lambda mark: lambda rows: any(f"{mark} Opus 5.5" in cell_text(row) for row in rows
                                           ) and not any("Sonnet" in plain(row) for row in rows)
        self.shows(on("□"))
        before = self.settled()
        choice = next(n for n, row in enumerate(before) if "□ Opus 5.5" in cell_text(row))
        inside = range(plain(before[choice]).index("│") + 1, plain(before[choice]).rindex("│"))

        self.reached = on("■")
        self.term.keys("Space")
        self.blinks(before, choice, inside)
        after = self.past(choice)
        self.assertIn("■ Opus 5.5", cell_text(after[choice]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
