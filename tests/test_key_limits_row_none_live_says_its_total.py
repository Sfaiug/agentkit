"""A Limits row with no task live shows all its hours and usage together."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_rounds_table import open_at


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsRowNoneLive(unittest.TestCase):
    def test_twenty_tasks_with_none_live_show_their_total(self):
        term = open_at(self, 3, rows=[(1, 20, 0)], size=(117, 40))
        shown = term.wait("←→ value")
        self.assertIn("1 20 0% 0–16 •━━──────── 0% 20.0 h 10.0 h 5.0 h 20.0 h $5.54 · 12.0% in all",
                      [" ".join(line.split()) for line in shown.splitlines()])


if __name__ == "__main__":
    unittest.main()
