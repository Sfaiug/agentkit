"""`ak models --json` counts each orchestrator's outcomes of the last 30 days (`runs.seats`):
an outcome is the counted tasks whose first run names one plan line (`runs.plan_line`) under one
session (`runs.session`), owned by its earliest task's orchestrator and effort (`outcomes`), and
live where any of its tasks went live (`outcomes_live`).  A task whose first run names no line or
no session is in no outcome, the same line under two sessions is two outcomes, an orchestrator and
effort with outcomes alone has an entry after those with usage (by name and effort, null last),
and an outcome of no orchestrator effort counts in the entry of no name and no effort.

Black-box: tests/test_key_models_json_run_usage.py's Home, `runs` holding `session` and
`plan_line` written into its history.db as ak keeps them; judged by the output and exit code.
Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_key_models_json_counts_tasks_by_team as by_team
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import WeekMeters

RUN = {**by_team.RUN, "session": None, "plan_line": None}
TABLES = {**run_usage.TABLES, "runs": ", ".join(RUN)}
LINE = "API ships · written 2026-11-20 09:00"
OTHER = "Docs ship · written 2026-11-20 09:00"


class ModelsJsonCountsOutcomes(WeekMeters):
    seat = run_usage.ModelsJsonRunUsage.seat

    def setUp(self):
        super().setUp()
        self.rows["runs"] = []

    def task(self, run_id, days_ago, session="acme", plan_line=LINE, **fields):
        """A `runs` row ending `days_ago` before NOW, naming `session` and `plan_line`."""
        row = {**RUN, **by_team.run(run_id, days_ago, **fields),
               "session": session, "plan_line": plan_line}
        self.rows["runs"].append(tuple(row[column] for column in RUN))

    def seats(self):
        return self.answer(TABLES)["runs"]["seats"]

    def test_two_tasks_for_one_line_under_one_session_count_as_one_outcome(self):
        self.seat(35, 1_000, model=None, orchestrator="nova", effort="high")
        # second task written first so earliest-task ownership cannot depend on row order; a
        # different orchestrator's later live task still counts for the earliest task's
        self.task("fix-api-2", 4, orchestrator="sage")
        self.task("fix-api-1", 5, **by_team.FAILED)
        # non-tasks and out-of-window tasks count in no outcome
        self.task("fix-follow", 2, kind="follow-up", plan_line=OTHER)
        self.task("fix-pr", 2, kind="seat PR", change="acme/acme#1", plan_line=OTHER)
        self.task("fix-old", 31, plan_line=OTHER)
        self.assertEqual(self.seats(), [
            {"name": "nova", "effort": "high", "points": {}, "unrated": 1_000,
             **run_usage.IDLE, "outcomes": 1, "outcomes_live": 1}])

    def test_same_line_under_another_session_is_a_second_outcome_and_unlinked_tasks_count_none(self):
        # a relaunch of a failed task that merges counts as the same task and makes its outcome
        # live; a later task after the seat was renamed joins the same outcome
        self.home.write(".agentkit/state/session-acme.json", {"renamed": "acme-renamed"})
        self.home.write(".agentkit/state/session-acme-renamed.json", {"orchestrator": "nova"})
        self.task("write-cache", 5, **by_team.FAILED)
        self.task("finish-cache", 4, change="write-cache", plan_line=None)
        self.task("redo-cache", 3.5, session="acme-renamed", **by_team.FAILED)
        # same line under another session: a second outcome, failed
        self.task("docs-api", 3, session="docs", **by_team.FAILED)
        # tasks naming no line or no session count in no outcome
        self.task("no-line", 2, plan_line=None)
        self.task("blank-line", 2, plan_line="  ")
        self.task("no-session", 2, session=None)
        self.task("blank-session", 2, session="")
        self.assertEqual(self.seats(), [
            {"name": "nova", "effort": "high", "points": {}, "unrated": 0,
             **run_usage.IDLE, "outcomes": 2, "outcomes_live": 1}])

    def test_orchestrator_with_outcomes_alone_has_a_row_and_effortless_outcomes_join_none(self):
        self.seat(35, 1_000, model=None, orchestrator="vega", effort="high")
        self.task("alto-live", 4, orchestrator="alto", orchestrator_effort="low")
        self.task("alto-fail", 3, orchestrator="alto", orchestrator_effort="low",
                  plan_line=OTHER, **by_team.FAILED)
        self.task("none-live", 4, session="old", orchestrator="nova", orchestrator_effort=None)
        self.task("blank-fail", 3, session="old", orchestrator="sage", orchestrator_effort=" ",
                  plan_line=OTHER, **by_team.FAILED)
        self.assertEqual(self.seats(), [
            {"name": "vega", "effort": "high", "points": {}, "unrated": 1_000, **run_usage.IDLE},
            {"name": "alto", "effort": "low", "points": {}, "unrated": 0,
             **run_usage.IDLE, "outcomes": 2, "outcomes_live": 1},
            {"name": None, "effort": None, "points": {}, "unrated": 0,
             **run_usage.IDLE, "outcomes": 2, "outcomes_live": 1}])


if __name__ == "__main__":
    unittest.main()
