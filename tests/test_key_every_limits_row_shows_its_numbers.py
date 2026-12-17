"""Every row of a table on `config · limits` shows its numbers, however few tasks it counts:
the likely range beside `merged` says how little a few tell.  A row of 14 tasks, 7 merged,
reads `50% 27–73`, its bar, hours and usage beside a row of 20 tasks, where it read `14` alone.

The owner, asked on 1 Dec 2026 what a row of few tasks shows, picked its likely range.
Black-box on the page tests/test_key_limits_rounds_table.py builds, judged by the screen
without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_rounds_table import HEADING, TABLE, open_at
from test_key_limits_size_table import drawn


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EveryLimitsRowShowsItsNumbers(unittest.TestCase):
    def test_a_row_of_14_tasks_shows_its_numbers_beside_a_row_of_20(self):
        # 2's 14 tasks each build 1 h, 2.0 h for each of the 7 merged
        open_at(self, 3, rows=[(1, 20, 16), (2, 14, 7)], size=(110, 40)).wait(drawn(
            [TABLE[0], TABLE[1].replace("19%", "47%"),
             "2          14  50% 27–73  ───━━•━━───             68%     2.0 h      1.0 h      0.5 h"
             "    2.0 h             -"], HEADING))


if __name__ == "__main__":
    unittest.main()
