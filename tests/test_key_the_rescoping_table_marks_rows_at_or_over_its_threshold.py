"""Under `Rescoping threshold` on `config · limits`, the table of tasks by their first-review
issues (tests/test_key_limits_first_issues_table.py) marks `at or over` each row whose issues
are at or over the threshold held, as the other limits' tables mark `over` the rows past
theirs: the marks follow ← and →, with the threshold off no row is marked, and every row keeps
its numbers.  The mark says where the value held lies among past counts, never what a run
will do: a first review's raw count cannot tell that.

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

# (issues, tasks, tasks live), 6's tasks alone paid: a mark coming and going beside its usage
ROWS = [(5, 20, 10), (6, 20, 10), (7, 20, 10), (9, 20, 10)]
TABLE = ["issues  tasks     merged               building  reviewing  own tests  waiting         usage",
         "5          20  50% 30–70  ───━━•━━───     2.0 h      1.0 h      0.5 h    2.0 h             -",
         "6          20  50% 30–70  ───━━•━━───     2.0 h      1.0 h      0.5 h    2.0 h  $0.55 · 1.2%",
         "7          20  50% 30–70  ───━━•━━───     2.0 h      1.0 h      0.5 h    2.0 h             -",
         "9          20  50% 30–70  ───━━•━━───     2.0 h      1.0 h      0.5 h    2.0 h             -"]
SAID = (f"{HEADING} · last 30 days",)


def opened(case, threshold):
    """The page at `threshold`, 110 cells keeping the bars beside a mark."""
    return open_at(case, threshold, rows=ROWS, paid="fix-api-6-0", size=(110, 40))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RescopingTableMarksRowsAtOrOverItsThreshold(unittest.TestCase):
    def test_at_6_rows_6_7_and_9_are_marked_and_at_7_row_6_no_longer_is(self):
        term = opened(self, 6)
        term.wait(drawn(marked(TABLE, AT, 2, 3, 4), SAID))
        term.keys("Right")
        term.wait(drawn(marked(TABLE, AT, 3, 4), SAID))

    def test_with_the_threshold_off_no_row_is_marked(self):
        opened(self, 0).wait(drawn(TABLE, SAID))


if __name__ == "__main__":
    unittest.main()
