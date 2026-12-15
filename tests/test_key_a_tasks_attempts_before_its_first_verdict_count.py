"""`ak models --json` counts in what a task took (`runs`) the hours and usage of each run of its
kind its change ran before its first run with a verdict, one that errored or was stopped, in its
team, its crew and every view it is in; all else about the task, its reviews among it, still
comes from that first run with a verdict (tests/test_key_models_json_counts_tasks_by_team.py).
A change none of whose runs got a verdict is still no task.

Black-box: tests/test_key_models_json_run_usage.py's Home, the runs and their reviews written into
its history.db; judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_counts_tasks_by_team as by_team
from test_key_models_json_counts_tasks_by_team import STOPPED, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters

ERRORED = {**STOPPED, "final_state": "error"}


class ATasksAttemptsBeforeItsFirstVerdictCount(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn
    teams = by_team.ModelsJsonTeamUsage.teams

    def test_an_errored_first_run_s_hours_and_usage_count_in_its_relaunch_s_task(self):
        # acme/Max: 100 points a million tokens of anvil-1, taken by a seat of no orchestrator
        self.read(50, 10)
        self.seat(45, 100_000)
        self.read(40, 20)
        # fix-api errored after an hour of build worth 2 points, its relaunch passed after an
        # hour worth 1; fix-docs, stopped, is no task
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-api", role="executor")
        self.turn(35, (10_000, 0, 0, 0), run_id="fix-api-again", role="executor")
        self.turn(35, (40_000, 0, 0, 0), run_id="fix-docs", role="executor")
        found = self.teams([run("fix-api", 2, **ERRORED),
                            run("fix-api-again", 1, change="fix-api"),
                            run("fix-docs", 1, **STOPPED)])
        team, = found["teams"]
        # each run was reviewed once in round 1: the errored run's review is not the task's
        self.assertEqual((team["tasks"], team["live"], team["reviews"]), (1, 1, 1))
        took = {"points": {"acme": {"Max": 3}}, "unrated": 0}
        self.assertEqual(team["usage_live"]["executor"], took)
        for row in (team, *found["crews"], *found["rounds"]):
            self.assertEqual((row["hours"]["build"], row["usage"]["executor"]), (2, took))


if __name__ == "__main__":
    unittest.main()
