"""Under `Rescoping threshold` on `config · limits`, the table of tasks by first-review issues
(tests/test_key_limits_first_issues_table.py) marks `at or over` each row whose issues are at
or over the threshold held, as the other limits' tables mark `over`: the marks follow ← and →,
off marks none, and no row's numbers move.  The mark says where the value held lies among past
counts, never what a run will do: a first review's raw count cannot tell that.

The owner, asked on 30 Nov 2026 whether the sentences under each table go because the table
already marks the rows past the limit: "Remove them".  Black-box, its page built as
tests/test_key_limits_first_issues_table.py builds it; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_first_issues_table import AT, HEADING, open_at
from test_key_limits_size_table import drawn, marked

# (issues, tasks, tasks live): 6 and 9 merged none, their numbers totals; 7's tasks alone paid
ROWS = [(5, 20, 10), (6, 20, 0), (7, 20, 10), (9, 5, 0)]
TABLE = ["issues  tasks     merged  in first run  building  reviewing  own tests  waiting         usage",
         "5          20  50% 30–70           50%     2.0 h      1.0 h      0.5 h    2.0 h             -",
         "6          20    0% 0–16            0%    20.0 h     10.0 h      5.0 h   20.0 h             -  in all",
         "7          20  50% 30–70           50%     2.0 h      1.0 h      0.5 h    2.0 h  $0.55 · 1.2%",
         "9           5    0% 0–43            0%     5.0 h      2.5 h      1.2 h    5.0 h             -  in all"]
SAID = (f"{HEADING} · last 30 days",)


def opened(case, threshold):
    """The page at `threshold`, 115 cells keeping the columns beside a mark and `in all`, and
    never the bars, so that no mark moves a number; at 120 a mark drops the bars
    (tests/test_key_limits_first_issues_table.py)."""
    return open_at(case, threshold, rows=ROWS, paid="fix-api-7-0", size=(115, 40))


def held(value, *rows):
    """One screen's test, as tmux may be read mid-draw: `value` held over TABLE, `rows` marked."""
    shows = drawn(marked(TABLE, AT, *rows), SAID)
    return lambda screen: value in screen and shows(screen)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RescopingTableMarksRowsAtOrOverItsThreshold(unittest.TestCase):
    def test_at_6_rows_6_7_and_9_are_marked_and_at_7_row_6_no_longer_is(self):
        term = opened(self, 6)
        term.wait(held("◂ 6 ▸", 2, 3, 4))
        term.keys("Right")
        term.wait(held("◂ 7 ▸", 3, 4))

    def test_opened_off_none_is_marked_and_no_step_on_or_back_moves_a_number(self):
        term = opened(self, 0)
        term.wait(held("off ▸"))
        for key, value in (("Right", 1), ("Right", 2), ("Left", 1), ("Left", 0), ("Right", 1)):
            term.keys(key)
            term.wait(held(f"◂ {value} ▸", 1, 2, 3, 4) if value else held("off ▸"))


if __name__ == "__main__":
    unittest.main()
