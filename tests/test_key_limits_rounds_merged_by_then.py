"""Under `Review rounds` and `Extra rounds…`, `config · limits` shows `merged by then` after
`merged` and its bar: cumulative merged tasks through each row as a whole percent of all rows'
tasks.  The first-review-issues table keeps its own columns.

Asked on 16 Dec 2026 which of the 24 Nov 2026 screen's missing numbers the tables should get,
the owner: 'Add "merged by then"'.  Black-box through `config · limits`; fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_evidence_is_its_table import LIMITS
from test_key_limits_rounds_table import HEADING, open_at
from test_key_limits_size_table import drawn

# (rounds, tasks, live): 100 tasks in all; with review_rounds = 1, rounds 2 and 3 are extra 1 and 2
ROWS = [(0, 10, 0), (1, 40, 20), (2, 30, 15), (3, 20, 5)]
ROUNDS = [
    "rounds  tasks     merged               merged by then  building  reviewing  own tests  waiting         usage",
    "0          10    0% 0–28  •━━━───────              0%    10.0 h      5.0 h      2.5 h   10.0 h             -  in all",
    "1          40  50% 35–65  ────━•━────             20%     2.0 h      1.0 h      0.5 h    2.0 h  $0.28 · 0.6%",
    "2          30  50% 33–67  ───━━•━━───             35%     2.0 h      1.0 h      0.5 h    2.0 h             -  over",
    "3          20  25% 11–47  ─━•━━━─────             40%     4.0 h      2.0 h      1.0 h    4.0 h             -  over",
]
EXTRA = [
    "rounds  tasks     merged               merged by then  building  reviewing  own tests  waiting  usage",
    "1          30  50% 33–67  ───━━•━━───             30%     2.0 h      1.0 h      0.5 h    2.0 h      -",
    "2          20  25% 11–47  ─━•━━━─────             40%     4.0 h      2.0 h      1.0 h    4.0 h      -",
]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RoundsMergedByThen(unittest.TestCase):
    def test_both_rounds_tables_show_cumulative_merged_share_and_issues_does_not(self):
        term = open_at(self, 1, rows=ROWS, size=(118, 40))
        term.wait(drawn(ROUNDS, HEADING))
        term.keys("j", "j", "j")
        term.wait(drawn(EXTRA, (f"{LIMITS['extra_rounds'][3]} · last 30 days",)))
        term.keys("j")
        issues = LIMITS["rescope_findings"]
        shown = term.wait(lambda screen: f"› {issues[0]}" in screen
                          and f"  {issues[3]} · last 30 days\n" in screen
                          and "in first run" in screen)
        self.assertNotIn("merged by then", shown)


if __name__ == "__main__":
    unittest.main()
