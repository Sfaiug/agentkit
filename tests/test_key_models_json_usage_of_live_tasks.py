"""`ak models --json` says of each team (`runs.teams`) what its tasks that went live took
(`usage_live`), shaped as its `usage` (tests/test_key_models_json_counts_tasks_by_team.py): what
every run of a task live as `live` counts it took by role, a failed first run of it included, and,
as `orchestrator`, the team's orchestrator usage by its live tasks over its tasks.  A team none of
whose tasks went live says the empty usage of each role.  What did not go live is `usage` less
`usage_live`.

Black-box: tests/test_key_models_json_run_usage.py's Home, the runs and their reviews written into
its history.db; judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_counts_tasks_by_team as by_team
from test_key_models_json_counts_tasks_by_team import FAILED, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import EMPTY
from test_key_models_json_week_meters import WeekMeters


class ModelsJsonUsageOfLiveTasks(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn
    teams = by_team.ModelsJsonTeamUsage.teams

    def setUp(self):
        super().setUp()
        # acme/Max: 100 points a million tokens of anvil-1, taken by a seat of no orchestrator
        self.read(50, 10)
        self.seat(45, 100_000)
        self.read(40, 20)

    def test_a_task_live_at_its_second_run_counts_both_runs_and_a_failed_one_none(self):
        self.turn(35, (100_000, 0, 0, 0), run_id="write-cache", role="executor")
        self.turn(35, (50_000, 0, 0, 0), run_id="finish-cache", role="executor")
        self.turn(35, (2_000, 0, 0, 0), model="anvil-9", run_id="finish-cache", role="reviewer")
        self.turn(35, (30_000, 0, 0, 0), run_id="fix-docs", role="executor")
        team, = self.teams([run("write-cache", 4, **FAILED),
                            run("finish-cache", 3, change="write-cache"),
                            run("fix-docs", 2, **FAILED)])["teams"]
        self.assertEqual((team["tasks"], team["live"]), (2, 1))
        self.assertEqual(team["usage_live"], {
            **EMPTY, "executor": {"points": {"acme": {"Max": 15}}, "unrated": 0},
            "reviewer": {"points": {}, "unrated": 2_000}})

    def test_its_orchestrator_part_is_the_team_s_by_live_tasks_over_tasks(self):
        # nova at high took 15 points and 3,002 unrated tokens: 2/3 to team max, 1/3 to team low
        self.seat(35, 150_000, orchestrator="nova", effort="high")
        self.seat(35, 3_002, model="anvil-9", orchestrator="nova", effort="high")
        found = self.teams([run("fix-api", 5), run("fix-docs", 4, **FAILED),
                            run("fix-login", 2, executor_effort="low")])
        # team max: 10 points and 2,001.33 tokens, half of them live; team low's one task is
        # live: each 1,000.67 tokens, 3,002 / 3 to six significant digits
        self.assertEqual({team["executor"]["effort"]: team["usage_live"]["orchestrator"]
                          for team in found["teams"]},
                         {"max": {"points": {"acme": {"Max": 5}}, "unrated": 1_000.67},
                          "low": {"points": {"acme": {"Max": 5}}, "unrated": 1_000.67}})

    def test_live_tasks_say_no_more_than_all_where_the_orchestrator_changed_release(self):
        # nova-6's one task, live, takes all its tokens; nova-7's go half to each of its two, one
        # live: 1,234,567 of 1,234,568, both to six significant digits
        self.seat(35, 1_234_566, model="nova-6", orchestrator="nova", effort="high")
        self.seat(35, 2, model="nova-7", orchestrator="nova", effort="high")
        crew, = self.teams([run("fix-api", 5, orchestrator_model="nova-6"),
                            run("fix-docs", 4, orchestrator_model="nova-7"),
                            run("fix-login", 2, orchestrator_model="nova-7", **FAILED)])["crews"]
        self.assertEqual([crew[part]["orchestrator"]["unrated"] for part in ("usage", "usage_live")],
                         [1_234_570] * 2)

    def test_a_team_with_no_task_live_says_the_empty_usage(self):
        self.seat(35, 2_000, model="anvil-9", orchestrator="nova", effort="high")
        self.turn(35, (100_000, 0, 0, 0), run_id="fix-api", role="executor")
        team, = self.teams([run("fix-api", 3, **FAILED)])["teams"]
        self.assertEqual((team["usage"]["executor"]["points"], team["usage_live"]),
                         ({"acme": {"Max": 10}}, EMPTY))


if __name__ == "__main__":
    unittest.main()
