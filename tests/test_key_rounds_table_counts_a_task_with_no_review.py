"""Tasks that reached no review appear first under Review rounds."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_rounds_table import FAILED, HEADING, TABLE, drawn, opened, paid_home, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RoundsTableCountsATaskWithNoReview(unittest.TestCase):
    def test_twenty_tasks_with_no_review_precede_twenty_with_one_round(self):
        off = [run(f"fix-api-{n}", 1, reviewer=None, no_review=1, rounds_used=0,
                   reviewer_seconds=0) for n in range(10)]
        failed = [run(f"fix-docs-{n}", 2, rounds_used=0, reviewer_seconds=0, **FAILED)
                  for n in range(10)]
        reviewed = [run(f"fix-menu-{n}", 3, **({} if n < 10 else FAILED)) for n in range(20)]
        home = paid_home(self, {"review_rounds": 0}, reviewed + failed + off,
                         [(row["run_id"], 1, "medium") for row in reviewed], "fix-api-0")
        table = [TABLE[0],
                 "0          20  50% 30–70  ───━━•━━───     2.0 h      0.0 h      0.5 h    2.0 h  $0.55 · 1.2%",
                 "1" + TABLE[2][1:]]
        opened(self, home, "Review rounds").wait(drawn(table, HEADING))


if __name__ == "__main__":
    unittest.main()
