"""The `usage` column of `config · limits`'s tables reads as `your runs` writes usage: amount beside
its share of one login's week on its plan where every plan a row drew on has a price, and the
share alone where one has none, so an unpriced plan no longer turns every row to `-`.

The owner's ask: "how much usage is that of the week, and thus how much is that in euro or dollar
terms".  Black-box: history.db rows in the Home, `AK_BIN` in a person's terminal
(tests/fixtures/akterm.py), judged by the screen without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_size_table import TABLE, drawn, open_used, over, unbarred, with_usage


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsUsageShare(unittest.TestCase):
    def test_with_every_plan_priced_a_row_reads_amount_and_share(self):
        open_used(self, 300).wait(drawn(over(with_usage(unbarred(TABLE), "$3.69 · 8.0%",
                                                        last=""))))

    def test_with_an_unpriced_plan_the_same_row_reads_its_share_alone(self):
        open_used(self, 300, currency="EUR").wait(drawn(over(with_usage(TABLE, "8.0%", last=""))))


if __name__ == "__main__":
    unittest.main()
