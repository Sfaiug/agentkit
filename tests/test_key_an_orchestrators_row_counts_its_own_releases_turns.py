"""A name that moved releases keeps each release's turns and done checks in its own row."""

from contextlib import closing
import json
import sqlite3
import unittest

from fixtures.akscreen import ENV
from test_key_models_json_counts_turns_and_done_checks import TABLES
from test_key_models_json_week_meters import DAY, THEN
from test_key_models_own_tables import home_of


class OrchestratorReleases(unittest.TestCase):
    def test_one_name_at_one_effort_ran_two_releases(self):
        releases = [("nova-1", THEN - DAY, 10, 0), ("nova-2", THEN, 100, 2)]
        teams = [(model, 20, 20, {"orchestrator_harness": "claude", "orchestrator_model": model,
                                  "started_at": at - 600, "finished_at": at})
                 for model, at, _, _ in releases]
        with home_of(teams) as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute(f"CREATE TABLE seat_turns ({TABLES['seat_turns']})")
                db.execute("CREATE TABLE seat_turn_models (event PRIMARY KEY, harness, model)")
                db.execute(f"CREATE TABLE done_checks ({TABLES['done_checks']}, "
                           "orchestrator_harness, orchestrator_model)")
                for model, at, seconds, gaps in releases:
                    for n in range(20):
                        event = f"claude:{model}-{n}"
                        db.execute("INSERT INTO seat_turns VALUES "
                                   "(?, 'acme', ?, ?, 'default', 'nova', 'high')",
                                   (event, at, seconds))
                        db.execute("INSERT INTO seat_turn_models VALUES (?, 'claude', ?)",
                                   (event, model))
                        db.execute("INSERT INTO done_checks VALUES "
                                   "('acme', 'nova', 'high', ?, ?, 'claude', ?)", (at, gaps, model))
                # A check from before releases were recorded counts in its seat's row alone.
                db.execute("INSERT INTO done_checks VALUES "
                           "('acme', 'nova', 'high', ?, 1, NULL, NULL)", (THEN - 2 * DAY,))
            done = home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        data = json.loads(done.out)
        rows = data["own"]["orchestrator"]
        self.assertEqual({row["model"]: (row["turns"], row["turn_seconds"], row["checks"],
                                         row["gaps"]) for row in rows if row["tasks"]},
                         {"nova-1": (20, 10, 20, 0), "nova-2": (20, 100, 20, 40)})
        seat, = data["runs"]["seats"]
        self.assertEqual((seat["name"], seat["effort"], seat["turns"], seat["turn_seconds"],
                          seat["checks"], seat["gaps"]), ("nova", "high", 40, 55, 41, 41))


if __name__ == "__main__":
    unittest.main()
