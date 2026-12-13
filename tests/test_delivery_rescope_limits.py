"""Changing the rescoping threshold leaves first-review counts and costs intact."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_evidence_is_its_table import stands
from test_key_limits_first_issues_table import TABLE, open_at
from test_key_limits_size_table import unbarred


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RescopeLimits(unittest.TestCase):
    def test_the_same_history_at_the_threshold_above_it_and_off(self):
        # Half the tasks with two issues merged. Lower the threshold past them, then turn it off.
        term = open_at(self, 2)
        table = unbarred(TABLE)
        term.wait(stands("rescope_findings", 2, table=table))
        for key, value in (("Left", 1), ("Left", 0), ("Right", 1)):
            term.keys(key)
            term.wait(stands("rescope_findings", value, table=table))


if __name__ == "__main__":
    unittest.main()
