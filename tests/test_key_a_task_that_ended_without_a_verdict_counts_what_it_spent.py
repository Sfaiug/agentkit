"""`ak models --json` counts a change none of whose runs of kind `task` got a verdict (`runs`) as
one task that did not merge, all its runs its task and what it took, in the team, the crew and
every view of its first run, as a task whose runs all failed counts
(tests/test_key_models_json_counts_tasks_by_team.py), even where a stop landed after a merge:
once every run of it in the history has ended, the last end in the window, and one recorded
build or review seconds or tokens.  One with a run still going, or with none that recorded work,
is no task.

Black-box: tests/test_key_models_json_run_usage.py's Home, the runs written unreviewed into its
history.db; judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_a_tasks_attempts_before_its_first_verdict_count import ERRORED
from test_key_models_json_counts_tasks_by_team import RUNNING, STOPPED, raw_history, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import WeekMeters

NO_WORK = {"executor_seconds": 0, "reviewer_seconds": 0, "executor_tokens": 0,
           "reviewer_tokens": 0}


class ATaskThatEndedWithoutAVerdictCountsWhatItSpent(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def test_a_stopped_task_that_worked_counts_unmerged_one_still_going_or_idle_not(self):
        # acme/Max: 100 points a million tokens of anvil-1, taken by a seat of no orchestrator
        self.read(50, 10)
        self.seat(45, 100_000)
        self.read(40, 20)
        # fix-docs stopped after an hour of build worth 4 points, never reviewed; fix-menu,
        # stopped after a build worth 2, runs again; fix-typo errored having spent nothing;
        # fix-cache was stopped after an hour of build and its merge
        self.turn(35, (40_000, 0, 0, 0), run_id="fix-docs", role="executor")
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-menu", role="executor")
        raw_history(self.home, [run("fix-docs", 1, **STOPPED, reviewer_seconds=0),
                                run("fix-typo", 1, **ERRORED, **NO_WORK),
                                run("fix-menu", 2, **STOPPED),
                                run("fix-menu-again", 0.5, change="fix-menu", **RUNNING),
                                run("fix-cache", 1, **{**STOPPED, "changed_lines": 3})], [])
        found = self.answer(TABLES)["runs"]
        team, = found["teams"]
        self.assertEqual((team["first_run"], team["reviews"]), (0, 0))
        self.assertEqual(team["usage_live"]["executor"], {"points": {}, "unrated": 0})
        self.assertEqual([row["rounds"] for row in found["rounds"]], [0])
        took = {"points": {"acme": {"Max": 4}}, "unrated": 0}
        for row in (team, *found["crews"], *found["rounds"]):
            self.assertEqual((row["tasks"], row["live"], row["hours"]["build"],
                              row["usage"]["executor"]), (2, 0, 2, took))


if __name__ == "__main__":
    unittest.main()
