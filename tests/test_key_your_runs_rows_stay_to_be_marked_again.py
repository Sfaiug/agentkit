"""On `config · your runs` every row the page opened with stays in that role's table
in its opening order, whatever is marked, and a role with no model marked constrains nothing:
unmarking the only builder and the only reviewer leaves every row the page opened with still on
it, the orchestrator's row counting all its tasks, and Space on the builder's and reviewer's rows
marks them again and brings back the page as it opened; a row with no task under the marks as they
stand counts those it did with others and can be marked like any other.  Black-box: `AK_BIN` in a
terminal in every colour over tests/test_key_your_runs_screen.py's history, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_your_runs_highlight import rested
from test_key_your_runs_screen import AT_100, counted
from test_key_your_runs_space_marks import Opened


class YourRunsRowsStayToBeMarkedAgain(Opened):
    def test_with_builder_and_reviewer_unmarked_every_row_stays_and_can_be_marked_again(self):
        self.open()
        # unmark the only builder: builder constrains nothing, all six rows stay in opening order
        counted(self.term, "Marked together: 33 of 64", "●44 ○20 □44 □20 ■64 □30",
                "Down", "Down", "Space")
        # unmark the only reviewer too: every opening row stays and nova high counts all 74 tasks
        counted(self.term, "Marked together: 33 of 94", "●74 ○20 □74 □20 □64 □30",
                "Down", "Down", "Space")
        # Space on the builder marks it again, and Space on the reviewer restores the opening page
        counted(self.term, "Marked together: 23 of 74", "●54 ○20 ■74 □20 □44 □30",
                "Up", "Up", "Space")
        self.term.keys("Down", "Down")
        rested(self.term, AT_100[11:12], AT_100, "Space")

    def test_a_row_of_no_task_with_the_team_stays_in_place_and_can_be_marked(self):
        self.open()
        # switch reviewer to echo alone: gale (reviewed only by crux) stays, its 20 tasks with others
        rested(self.term, AT_100[12:13], AT_100, *["Down"] * 5)
        counted(self.term, "Marked together: 23 of 74", "●54 ○20 ■74 □20 ■44 ■30", "Space")
        echo = counted(self.term, "Marked together: 0 of 30", "●30 ○20 ■30 □20 □44 ■30", "Up", "Space")
        # No merge and no usage should not add a line of three missing amounts.
        self.assertEqual(echo.splitlines().index(AT_100[12].replace("□", "■")), self.shown.index(AT_100[12]))
        # mark gale's row in place, then unmark bolt so only a pair of no task is marked
        counted(self.term, "Marked together: 0 of 30", "●30 ○20 ■30 ■20 □64 ■30", "Up", "Space")
        counted(self.term, "Marked together: 0", "●74 ○20 □30 ■20 □20 ■30", "Up", "Space")


if __name__ == "__main__":
    unittest.main()
