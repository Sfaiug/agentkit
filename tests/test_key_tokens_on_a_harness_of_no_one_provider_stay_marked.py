"""`ak models --json` keeps the tokens of a row it can tie to no one provider `unrated` under its
model, in its role's `runs.usage` or its seat's entry of `runs.seats`: a worker turn or seat row
on a harness no configured provider runs alone, or a turn whose `harness` receipt is gone.  Such
a row is in no step, so the rates fitted beside it stay as they were.

Black-box: rows as tests/test_key_models_json_run_usage.py's ModelsJsonRunUsage writes them;
judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters

IDLE = run_usage.IDLE


class TokensOnAHarnessOfNoOneProviderStayMarked(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def test_rows_of_no_one_provider_are_unrated_and_leave_the_rate_alone(self):
        # acme/Max: 10 points for the 100,000 tokens of anvil-1 on echo -> 100 points a million
        self.read(50, 0)
        self.seat(45, 100_000, orchestrator="nova", effort="high")
        self.turn(45, (100_000, 0, 0, 0), harness="other")
        self.seat(45, 200_000, harness="other", orchestrator="bolt", effort="low")
        self.turn(45, (100_000, 0, 0, 0), role="reviewer")
        Path(self.rows["turn_usage"][-1][2], "harness").unlink()
        self.read(40, 10)
        answer = self.answer(run_usage.TABLES)
        self.assertEqual(answer["runs"]["usage"], {
            "executor": {"points": {}, "unrated": 100_000},
            "reviewer": {"points": {}, "unrated": 100_000},
            "orchestrator": {"points": {"acme": {"Max": 10}}, "unrated": 200_000}})
        self.assertEqual(answer["runs"]["seats"], [
            {"name": "nova", "effort": "high", "points": {"acme": {"Max": 10}}, "unrated": 0,
             **IDLE},
            {"name": "bolt", "effort": "low", "points": {}, "unrated": 200_000, **IDLE}])
        self.assertEqual(answer["week_meters"], {"acme": {"Max": {
            "points": 10, "counted": 1,
            "tokens": {"anvil-1": {"input": 100_000, "cache_write": 0, "cache_read": 0, "output": 0}},
            "rates": {"anvil-1": 100}}}})


if __name__ == "__main__":
    unittest.main()
