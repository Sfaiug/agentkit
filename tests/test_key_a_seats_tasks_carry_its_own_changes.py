"""Each team, crew and row of their views of `ak models --json`'s `runs`, and of its top-level
views, holds beside its `usage` what the own changes of its tasks' writers took (`usage_own`):
each writer's, by name and effort as recorded, own changes' shares of its seat's usage
(tests/test_key_a_seats_own_changes_take_their_share_of_its_usage.py) and their runs' usage,
divided evenly over the tasks it wrote in the window, none for a writer of no task there.
`ak models`'s team line prices `usage_own` with `usage`.  The owner, 24 Nov 2026: "all spend
we do shall flow in the calcualtion and correctly split across the three roles."  Black-box,
judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akscreen import ENV
from test_key_a_seats_own_changes_take_their_share_of_its_usage import own, points
from test_key_models_json_counts_tasks_by_team import history, run
from test_key_models_json_week_meters import WeekMeters
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import EMPTY, TABLES

# a task the team now did, built by bolt at high and reviewed by anvil
TASK = {"executor": "bolt", "executor_effort": "high", "reviewer": "anvil"}


class ASeatsTasksCarryItsOwnChanges(WeekMeters):
    seat, turn = run_usage.ModelsJsonRunUsage.seat, run_usage.ModelsJsonRunUsage.turn

    def counted(self, *rows):
        """`ak models --json`'s `runs` of `rows` and the orchestrating role line under the team
        line, nova's seat at high taking 300 points (3,000,000 tokens of anvil-1) on Max at $260
        a month."""
        for n in range(3):      # a reading holds 100 at most: one login's week filled thrice
            self.read(50 - 3 * n, 0)
            self.read(49 - 3 * n, 100)
        self.seat(49.5, 3_000_000, orchestrator="nova", effort="high")
        with (self.home.path / ".agentkit/config.toml").open("a") as config:
            config.write("\n[money.paid.USD.acme]\nMax = 260\n")
        history(self.home, rows, [])
        found = self.answer(TABLES)["runs"]
        shown = self.home.ak("models", env={**ENV, "COLUMNS": "200"})
        self.assertEqual(shown.code, 0, shown.err)
        return found, shown.out.splitlines()[1]

    def test_twenty_tasks_carry_the_share_of_their_seat_s_ten_own_changes(self):
        found, took = self.counted(*(run(f"fix-{n}", 2, **TASK) for n in range(20)),
                                   *(own(f"pr-{n}", 10) for n in range(10)))
        team, = found["teams"]
        self.assertEqual([(row["usage"]["orchestrator"], row["usage_own"]["orchestrator"])
                          for row in (team, *team["rounds"], *found["rounds"])],
                         [(points(200), points(100))] * 3)
        # 300 points (100 of them own changes) of $260 a month over 20 merged tasks
        self.assertEqual(took,
                         "  orchestrating  ━━━━━━━━━━━  $9.00 · 15.0%  $3.00 of it its own changes")

    def nothing_carried(self, found):
        """Every `usage_own` of `found`'s one team, its crew and their views, empty."""
        self.assertEqual(len(found["teams"]), 1)
        teams = [*found["teams"], *found["crews"]]
        rows = [*teams, *(row for team in (*teams, found)
                          for view in ("sizes", "first_issues", "rounds") for row in team[view])]
        self.assertEqual([row["usage_own"] for row in rows], [EMPTY] * len(rows))

    def test_a_seat_with_an_own_change_and_no_task_leaves_every_usage_own_empty(self):
        # nova at high wrote the own change, its seat's 300 points, and no task; sage the task
        found, _ = self.counted(run("fix-api", 2, **TASK, orchestrator="sage"), own("pr-docs", 10))
        self.assertEqual(found["own_sizes"][0]["usage"]["orchestrator"], points(300))
        self.nothing_carried(found)

    def test_two_writers_at_no_effort_keep_their_own_changes_apart(self):
        # vega wrote an own change reviewed at a cost and lyra the task: two writers, one seat
        self.turn(49.5, (1_000_000, 0, 0, 0), run_id="pr-cache", role="reviewer")
        found, _ = self.counted(
            run("fix-ui", 2, **TASK, orchestrator="lyra", orchestrator_effort=None),
            {**own("pr-cache", 10, "vega"), "own_orchestrator_effort": None})
        self.assertNotEqual(found["own_sizes"][0]["usage"]["reviewer"], EMPTY["reviewer"])
        self.nothing_carried(found)

    def test_priced_own_changes_show_money_even_when_task_usage_has_an_unpriced_plan(self):
        self.read(50, 0)
        self.turn(45, (100_000, 0, 0, 0), run_id="pr-docs", role="reviewer")
        self.read(40, 20)
        self.read(50, 0, plan="Other", account="second")
        self.turn(45, (100_000, 0, 0, 0), run_id="fix-0", role="reviewer", account="second")
        self.read(40, 10, plan="Other", account="second")
        with (self.home.path / ".agentkit/config.toml").open("a") as config:
            config.write("\n[money.paid.USD.acme]\nMax = 260\n")
        history(self.home, [*(run(f"fix-{n}", 2, **TASK) for n in range(20)),
                            own("pr-docs", 10)], [])
        self.answer(TABLES)
        shown = self.home.ak("models", env={**ENV, "COLUMNS": "120"})
        self.assertEqual(shown.code, 0, shown.err)
        self.assertIn("  reviewing  1.5%  $0.60 of it its own changes", shown.out.splitlines())


if __name__ == "__main__":
    unittest.main()
