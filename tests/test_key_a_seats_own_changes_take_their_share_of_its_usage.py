"""A seat's usage divides evenly over everything it wrote, each task and each own change one
share (`ak models --json`'s `runs`): an own change holds its share of the `seats` entry its first
run's `own_orchestrator` and `own_orchestrator_effort` name in its `own_sizes` row's
`usage.orchestrator`, one naming no `own_orchestrator` none, one of no size (review off) its
share in no row; the top level's `usage.orchestrator` and `seats` hold the whole.  The owner,
24 Nov 2026: "all spend we do shall flow in the calcualtion and correctly split across the three
roles."  Black-box: usage recorded as tests/test_key_models_json_run_usage.py records it, the
runs as tests/test_key_models_json_counts_tasks_by_team.py writes them; judged by the output and
exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_counts_tasks_by_team import raw_history, run
from test_key_models_json_week_meters import WeekMeters
import test_key_models_json_run_usage as run_usage
from test_key_models_json_run_usage import EMPTY, TABLES


def own(run_id, lines=None, writer="nova"):
    """An own change `writer` at high wrote, `lines` the size its first review read."""
    return run(run_id, 2, kind="seat PR", first_review_lines=lines, own_orchestrator=writer,
               own_orchestrator_effort="high")


def points(value):
    return {"points": {"acme": {"Max": value}}, "unrated": 0}


class ASeatsOwnChangesTakeTheirShareOfItsUsage(WeekMeters):
    seat = run_usage.ModelsJsonRunUsage.seat

    def runs(self, *rows):
        """`ak models --json`'s `runs` of `rows`, a task nova's at high (`run`), beside nova's
        seat at high of 30 points (300,000 tokens of anvil-1)."""
        self.read(50, 0)
        self.seat(45, 300_000, orchestrator="nova", effort="high")
        self.read(40, 30)
        raw_history(self.home, rows, [])
        found = self.answer(TABLES)["runs"]
        return found, [row["usage"]["orchestrator"]
                       for row in (*found["teams"], *found["own_sizes"])]

    def test_thirty_points_over_twenty_tasks_and_ten_own_changes_give_each_one(self):
        found, took = self.runs(*(run(f"fix-{n}", 2) for n in range(20)),
                                *(own(f"pr-{n}", 10) for n in range(10)), own("pr-no", 40, None))
        self.assertEqual(took, [points(20), points(10), EMPTY["orchestrator"]])
        self.assertEqual([found["usage"]["orchestrator"]["points"],
                          *(seat["points"] for seat in found["seats"])], [points(30)["points"]] * 2)

    def test_an_own_change_of_no_size_takes_its_share_in_no_row(self):
        _, took = self.runs(run("fix-api", 2), own("pr-docs", 10), own("pr-cache"))
        self.assertEqual(took, [points(10)] * 2)


if __name__ == "__main__":
    unittest.main()
