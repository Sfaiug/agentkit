"""A change's round budget tells what recorded reviews alone spent from what is reserved.

A round under way on a run still going holds its place in the budget, yet may come back
should that run end without a verdict: `reserved=False` counts only the recorded reviews,
the default counts both.  Offline: two run records of one change in a throwaway HOME.
"""

import unittest

from fixtures.sandbox import Sandbox

from agentkit import config, record, transitions

FIRST = "20260101-0600-first"
SPENT = ("3 review rounds spent on branch ak/first-2 across 2 runs: "
         "3 per pull request is the budget; split or redesign it")


class RecordedBudget(Sandbox):
    def run_of_the_change(self, name, rounds, **fields):
        """A run of the change with that many reviews recorded."""
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {
            "run_id": name, "change": FIRST, "round_summaries": [
                {"round": n, "verdict": "FAIL", "summary": ""} for n in range(1, rounds + 1)],
            **fields})

    def budget(self, **reserved):
        return transitions.round_budget(3, 3, change=FIRST, what="branch ak/first-2", **reserved)

    def test_an_active_round_is_reserved_but_not_confirmed_until_recorded(self):
        self.run_of_the_change(FIRST, 2, state="fail")
        self.run_of_the_change("20260101-0700-second", 0, state="running", step_round=1)
        self.assertEqual(self.budget(reserved=False), (1, None))
        self.assertEqual(self.budget(), (0, SPENT))
        self.run_of_the_change("20260101-0700-second", 1, state="running", step_round=1)
        self.assertEqual(self.budget(reserved=False), (0, SPENT))
        self.assertEqual(self.budget(), (0, SPENT))


if __name__ == "__main__":
    unittest.main()
