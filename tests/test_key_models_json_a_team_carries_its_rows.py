"""Each team of `ak models --json` (`runs.teams`) carries its own `rounds`, `sizes` and
`first_issues`: the rows the top-level lists of those names hold
(tests/test_key_models_json_counts_tasks_by_rounds.py,
tests/test_key_models_json_counts_tasks_by_size.py,
tests/test_key_models_json_counts_tasks_by_first_issues.py), over that team's tasks alone, with
the team's share of its orchestrator's usage split over them by each row's tasks over the team's;
`runs.rounds`, `runs.sizes` and `runs.first_issues` hold every team's rows summed exactly.

Black-box: the program `AK_BIN` names, set up and its history written as
tests/test_key_models_json_counts_tasks_by_team.py does; judged by the output and exit code.
Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_counts_tasks_by_first_issues import row as issues_row
from test_key_models_json_counts_tasks_by_rounds import row as rounds_row
from test_key_models_json_counts_tasks_by_size import size as size_row
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import WeekMeters


def used(exec_pts=0, rev_pts=0, rev_unrated=0, orch_pts=0, orch_unrated=0):
    def role(pts, unrated=0):
        return {"points": {"acme": {"Max": pts}} if pts else {}, "unrated": unrated}
    return {"executor": role(exec_pts), "reviewer": role(rev_pts, rev_unrated),
            "orchestrator": role(orch_pts, orch_unrated)}


class ModelsJsonTeamCarriesItsRows(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def test_two_teams_under_one_orchestrator_carry_their_own_rows_and_runs_sums_both(self):
        # acme/Max: 100 pts/M for anvil-1; nova at high took 10 points and 5,000 unrated tokens
        # over 5 tasks (2 points and 1,000 unrated per task)
        self.read(50, 10)
        self.seat(45, 100_000, orchestrator="nova", effort="high")
        self.read(40, 20)
        self.seat(35, 5_000, model="anvil-9", orchestrator="nova", effort="high")
        # team max: fix-api (1 round, 60 lines, 0 issues), write-cache + finish-cache (3 rounds,
        # 240 lines, 2 issues), and fix-plain (no size, no review, zero rounds)
        self.turn(35, (100_000, 0, 0, 0), run_id="fix-api", role="executor")
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-api", role="reviewer")
        self.turn(35, (30_000, 0, 0, 0), run_id="write-cache", role="executor")
        self.turn(35, (10_000, 0, 0, 0), run_id="finish-cache", role="executor")
        self.turn(35, (500, 0, 0, 0), model="anvil-9", run_id="finish-cache", role="reviewer")
        self.turn(35, (50_000, 0, 0, 0), run_id="fix-plain", role="executor")
        # team low: fix-login (3 rounds, 40 lines, 2 issues, failed) and fix-menu (2 rounds,
        # 150 lines, 1 issue, live)
        self.turn(35, (60_000, 0, 0, 0), run_id="fix-login", role="executor")
        self.turn(35, (1_500, 0, 0, 0), model="anvil-9", run_id="fix-login", role="reviewer")
        self.turn(35, (20_000, 0, 0, 0), run_id="fix-menu", role="executor")
        self.turn(35, (10_000, 0, 0, 0), run_id="fix-menu", role="reviewer")
        history(self.home, [
            run("fix-api", 5, first_review_lines=60),
            run("write-cache", 4, first_review_lines=120, **FAILED),
            run("finish-cache", 3, change="write-cache", first_review_lines=240),
            run("fix-plain", 2, reviewer_effort="medium", **FAILED),
            run("fix-login", 2, executor_effort="low", first_review_lines=40, **FAILED),
            run("fix-menu", 1, executor_effort="low", first_review_lines=150),
        ], [
            ("fix-api", 1, "medium", "PASS", 0),
            ("write-cache", 1, "medium", "FAIL", 2),
            ("write-cache", 2, "medium", "FAIL", 1),
            ("finish-cache", 1, "medium", "PASS", 0),
            ("fix-login", 1, "medium", "FAIL", 2),
            ("fix-login", 2, "medium", "FAIL", 1),
            ("fix-login", 3, "medium", "FAIL", 1),
            ("fix-menu", 1, "medium", "FAIL", 1),
            ("fix-menu", 2, "medium", "PASS", 0),
        ])
        found = self.answer(TABLES)["runs"]
        by_effort = {team["executor"]["effort"]: team for team in found["teams"]}
        self.assertEqual(set(by_effort), {"max", "low"})
        api = used(exec_pts=10, rev_pts=2, orch_pts=2, orch_unrated=1_000)
        cache = used(exec_pts=4, rev_unrated=500, orch_pts=2, orch_unrated=1_000)
        plain = used(exec_pts=5, orch_pts=2, orch_unrated=1_000)
        login = used(exec_pts=6, rev_unrated=1_500, orch_pts=2, orch_unrated=1_000)
        menu = used(exec_pts=2, rev_pts=1, orch_pts=2, orch_unrated=1_000)
        self.assertEqual(by_effort["max"]["rounds"], [
            rounds_row(0, 1, 0, 0, 1.0, plain),
            rounds_row(1, 1, 1, 1, 1.0, api),
            rounds_row(3, 1, 0, 1, 2.0, cache)])
        self.assertEqual(by_effort["max"]["sizes"], [
            size_row(100, 1, 1, 60, 1.0, api),
            size_row(300, 1, 1, 240, 2.0, cache)])
        self.assertEqual(by_effort["max"]["first_issues"], [
            issues_row(0, 1, 1, 1, 1.0, api),
            issues_row(2, 1, 0, 1, 2.0, cache)])
        self.assertEqual(by_effort["low"]["rounds"], [
            rounds_row(2, 1, 1, 1, 1.0, menu),
            rounds_row(3, 1, 0, 0, 1.0, login)])
        self.assertEqual(by_effort["low"]["sizes"], [
            size_row(100, 1, 0, 0, 1.0, login),
            size_row(200, 1, 1, 150, 1.0, menu)])
        self.assertEqual(by_effort["low"]["first_issues"], [
            issues_row(1, 1, 1, 1, 1.0, menu),
            issues_row(2, 1, 0, 0, 1.0, login)])
        self.assertEqual(found["rounds"], [
            rounds_row(0, 1, 0, 0, 1.0, plain),
            rounds_row(1, 1, 1, 1, 1.0, api),
            rounds_row(2, 1, 1, 1, 1.0, menu),
            rounds_row(3, 2, 0, 1, 3.0,
                       used(exec_pts=10, rev_unrated=2_000, orch_pts=4, orch_unrated=2_000))])
        self.assertEqual(found["sizes"], [
            size_row(100, 2, 1, 60, 2.0,
                     used(exec_pts=16, rev_pts=2, rev_unrated=1_500, orch_pts=4,
                          orch_unrated=2_000)),
            size_row(200, 1, 1, 150, 1.0, menu),
            size_row(300, 1, 1, 240, 2.0, cache)])
        self.assertEqual(found["first_issues"], [
            issues_row(0, 1, 1, 1, 1.0, api),
            issues_row(1, 1, 1, 1, 1.0, menu),
            issues_row(2, 2, 0, 1, 3.0,
                       used(exec_pts=10, rev_unrated=2_000, orch_pts=4, orch_unrated=2_000))])

    def test_fractional_orchestrator_shares_and_empty_breakdowns_add_up_exactly(self):
        # 1 unrated token split over 3 teams in the same row: 1/3 each, summing back to 1
        self.seat(35, 1, model="anvil-9", orchestrator="nova", effort="high")
        history(self.home, [
            run("fix-a", 4, executor_effort="max", first_review_lines=50),
            run("fix-b", 3, executor_effort="low", first_review_lines=60),
            run("fix-c", 2, executor_effort="high", first_review_lines=70),
            run("fix-bare", 1, orchestrator="vega", executor="echo"),
        ], [
            ("fix-a", 1, "medium", "PASS", 0),
            ("fix-b", 1, "medium", "PASS", 0),
            ("fix-c", 1, "medium", "PASS", 0),
        ])
        found = self.answer(TABLES)["runs"]
        by_key = {(team["executor"]["name"], team["executor"]["effort"]): team
                  for team in found["teams"]}
        views = ("rounds", "sizes", "first_issues")
        for effort in ("max", "low", "high"):
            for view in views:
                self.assertEqual(
                    by_key["bolt", effort][view][0]["usage"]["orchestrator"]["unrated"], 0.333333)
        bare = rounds_row(0, 1, 1, 1, 1.0)
        self.assertEqual([by_key["echo", "max"][view] for view in views], [[bare], [], []])
        self.assertEqual(found["rounds"], [bare, rounds_row(1, 3, 3, 3, 3.0, used(orch_unrated=1))])
        for view in ("sizes", "first_issues"):
            self.assertEqual((found[view][0]["tasks"],
                              found[view][0]["usage"]["orchestrator"]["unrated"]), (3, 1))


if __name__ == "__main__":
    unittest.main()
