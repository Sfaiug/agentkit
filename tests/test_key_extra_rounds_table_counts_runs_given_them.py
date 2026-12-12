"""Five rounds in one run earn a row under Extra rounds. Three then two on relaunch do not."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_extra_rounds_table import rows
from test_key_limits_rounds_table import FAILED, opened, paid_home, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ExtraRoundsTableCountsRunsGivenThem(unittest.TestCase):
    def test_only_the_twenty_tasks_with_two_extra_rounds_in_one_run_count(self):
        policy = '{"review_rounds": 3}'
        runs = []
        for n in range(20):
            change = f"fix-cache-{n}"
            runs.extend([run(f"fix-api-{n}", 1, rounds_used=5, policy=policy),
                         run(change, 2, rounds_used=3, policy=policy, **FAILED),
                         run(f"finish-cache-{n}", 1, change=change, rounds_used=2, policy=policy)])
        reviews = [(row["run_id"], at, "medium") for row in runs
                   for at in range(1, row["rounds_used"] + 1)]
        home = paid_home(self, {"review_rounds": 3}, runs, reviews, "fix-api-0")
        term = opened(self, home, "Review rounds")
        term.keys("j", "j", "j")
        term.wait(lambda screen: [line[:2] for line in rows(screen)] ==
                  [["rounds", "tasks"], ["2", "20"]])


if __name__ == "__main__":
    unittest.main()
