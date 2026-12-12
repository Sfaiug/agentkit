"""Tasks that reached no review appear first under Review rounds."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_rounds_table import HEADING, TABLE, drawn, open_at


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RoundsTableCountsATaskWithNoReview(unittest.TestCase):
    def test_twenty_tasks_with_no_review_precede_twenty_with_one_round(self):
        term = open_at(self, 0, rows=[(1, 20, 16), (0, 20, 10)])
        term.wait(drawn([TABLE[0], "0" + TABLE[2][1:], TABLE[1]], HEADING))


if __name__ == "__main__":
    unittest.main()
