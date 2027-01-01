"""`ak models --json` counts each orchestrator's jobs of the last 30 days (`runs.seats`): each
entry, an orchestrator at an effort, holds the first `done_checks` row of each job in the window
(`checks`) and the asks they found missing summed (`gaps`), a session's job beginning at its
first check and at the first after one that found no gap, an earlier check too, and a name
another seat takes being another session.  A job several models checked first is in none, nor is
its next check, unless that first check is marked to count an ask once (`asks_once`).  An
orchestrator and effort with done checks and no usage has an entry too, its `points` empty and
`unrated` 0, after every entry of usage, by name and effort, null last; a check naming no effort
counts in the entry of no name and no effort, where a team of no effort finds its seats' usage.

Black-box: tests/test_key_models_json_run_usage.py's Home, `done_checks` written
into its history.db as ak keeps them; judged by the output and exit code.  Fails against
/bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_week_meters import HOUR, THEN, WeekMeters
import test_key_models_json_run_usage as run_usage

TABLES = {**run_usage.TABLES,
          "seat_turns": "event, repo, at, seconds, account, orchestrator, effort",
          "done_checks": "session, model, effort, at, gaps"}
OUTSIDE = 40 * 24       # hours before THEN: before the window


class ModelsJsonCountsTurnsAndDoneChecks(WeekMeters):
    seat = run_usage.ModelsJsonRunUsage.seat

    def setUp(self):
        super().setUp()
        self.rows.update(seat_turns=[], done_checks=[])
        self.seat(35, 1_000, model=None, orchestrator="vega", effort="high")   # 1,000 unrated

    def check(self, ago, gaps, model="vega", effort="high"):
        """A done check of a seat orchestrated by `model` at `effort` that found `gaps`, ending
        `ago` hours before THEN."""
        self.rows["done_checks"].append(("acme", model, effort, THEN - ago * HOUR, gaps))

    def seats(self):
        return self.answer(TABLES)["runs"]["seats"]

    def test_a_job_counts_its_first_done_check_where_that_falls_in_the_window(self):
        self.check(OUTSIDE, 5)      # a job begun before the window, which the clean check ends
        self.check(30, 0)
        self.check(30, 3)           # the next job
        self.assertEqual(self.seats(), [
            {"name": "vega", "effort": "high", "points": {}, "unrated": 1_000,
             "checks": 1, "gaps": 3}])

    def told(self, columns, checks):
        """`seats`' one entry over `checks`, (session, gaps, what `columns` hold) each, an hour
        apart from 30 before THEN."""
        self.rows["done_checks"] = [(session, "vega", "high", THEN - (30 - n) * HOUR, gaps, *kept)
                                    for n, (session, gaps, *kept) in enumerate(checks)]
        seat, = self.answer({**TABLES, "done_checks": f"{TABLES['done_checks']}, {columns}"}
                            )["runs"]["seats"]
        return seat["checks"], seat["gaps"]

    def test_a_job_several_models_checked_first_counts_in_none(self):
        one, two = ("opus, fast", "claude"), ("opus, astra", "claude, codex")    # a name's comma
        self.assertEqual(self.told("checker, checker_harness", [
            ("fix-api", 3, *one), ("fix-web", 40, *two), ("fix-web", 5, *one),
            ("fix-web", 0, *one), ("fix-web", 7, *one)]), (2, 10))

    def test_a_job_several_models_checked_first_counts_where_marked_to_count_an_ask_once(self):
        # the last of each is its mark, None on a check from before it
        one, two = ("opus, fast", "claude", None), ("opus, astra", "claude, codex")
        self.assertEqual(self.told("checker, checker_harness, asks_once", [
            ("fix-api", 3, *one), ("fix-web", 40, *two, None), ("fix-web", 5, *one),
            ("fix-web", 0, *one), ("fix-web", 7, *one), ("fix-app", 20, *two, 1),
            ("fix-app", 1, *two, 1)]), (3, 30))

    def test_another_seat_of_the_same_name_starts_a_job_of_its_own(self):
        # a seat ended on a gap, two checks from before ak kept their seat; then one of its name;
        # and one of a seat not kept, whose name a seat made since then took
        self.assertEqual(self.told("seat", [
            ("acme", 5, None), ("acme", 4, 1.0), ("acme", 3, 1.0), ("acme", 2, 2.0),
            ("acme", 1, 2.0), ("fix-api", 6, None), ("fix-api", 8, THEN - 24.5 * HOUR)]), (4, 21))

    def test_an_orchestrator_with_checks_and_no_usage_has_an_entry_after_those_with_usage(self):
        self.check(30, 0, model="alto", effort="low")
        # a turn is no usage: alto's leaves its entry after vega's
        self.rows["seat_turns"].append(
            ("echo:turn", "acme", THEN - 30 * HOUR, 60, "default", "alto", "low"))
        self.check(30, 2, effort=None)          # vega's, of no effort
        self.assertEqual(self.seats(), [
            {"name": "vega", "effort": "high", "points": {}, "unrated": 1_000, **run_usage.IDLE},
            {"name": "alto", "effort": "low", "points": {}, "unrated": 0, "checks": 1, "gaps": 0},
            {"name": None, "effort": None, "points": {}, "unrated": 0, "checks": 1, "gaps": 2}])


if __name__ == "__main__":
    unittest.main()
