"""A name that moved releases keeps each release's turns and done checks in its own row."""

from contextlib import closing
import json
import re
import sqlite3
import unittest

from fixtures.akscreen import ENV
from test_key_models_json_counts_turns_and_done_checks import TABLES
from test_key_models_json_week_meters import DAY, THEN
from test_key_models_own_tables import home_of


class OrchestratorReleases(unittest.TestCase):
    def test_one_name_at_one_effort_ran_three_releases(self):
        # the last two one model on two harnesses; nobody's task ran the model nova,
        # whose id is the name the pick's row stands under
        releases = [("claude", "nova-1", THEN - DAY, 3600, 0), ("claude", "nova-2", THEN, 7200, 2),
                    ("codex", "nova-2", THEN, 14400, 1), ("claude", "nova", THEN, 18000, 3)]
        teams = [(f"{harness}-{model}", 20, 20, {
                     "orchestrator_harness": harness, "orchestrator_model": model,
                     "started_at": at - 600, "finished_at": at})
                 for harness, model, at, _, _ in releases[:3]]
        none = {"orchestrator_harness": "claude", "orchestrator_model": None}     # claude's pick
        kept = {f"{harness}-{model}": {"harness": harness, "model": model}
                for harness, model, *_ in releases[:3]}
        with home_of([*teams, ("none", 20, 20, none)],
                     kept={**kept, "nova": {"harness": "claude", "model": ""}}) as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute(f"CREATE TABLE seat_turns ({TABLES['seat_turns']})")
                db.execute("CREATE TABLE seat_turn_models (event PRIMARY KEY, harness, model)")
                db.execute(f"CREATE TABLE done_checks ({TABLES['done_checks']}, "
                           "orchestrator_harness, orchestrator_model)")
                for harness, model, at, seconds, gaps in releases:
                    for n in range(20):
                        event = f"{harness}:{model}-{n}"
                        db.execute("INSERT INTO seat_turns VALUES "
                                   "(?, 'acme', ?, ?, 'default', 'nova', 'high')",
                                   (event, at, seconds))
                        db.execute("INSERT INTO seat_turn_models VALUES (?, ?, ?)",
                                   (event, harness, model))
                        db.execute("INSERT INTO done_checks VALUES (?, 'nova', 'high', ?, ?, ?, ?)",
                                   (event, at, gaps, harness, model))       # each a job of its own
                # A turn of no recorded release is time of all its seat wrote.
                db.execute("INSERT INTO seat_turns VALUES "
                           "('claude:old', 'acme', ?, 144000, 'default', 'nova', 'high')", (THEN,))
                # A check from before releases were recorded counts in its seat's row alone.
                db.execute("INSERT INTO done_checks VALUES "
                           "('acme', 'nova', 'high', ?, 1, NULL, NULL)", (THEN - 2 * DAY,))
            done = home.ak("models", "--json", env=ENV)
            shown = home.ak("models", env=ENV).out
        self.assertEqual(done.code, 0, done.err)
        data = json.loads(done.out)
        rows = data["own"]["orchestrator"]
        self.assertEqual({(row["harness"], row["model"]): (row["checks"], row["gaps"])
                          for row in rows if row["tasks"]},
                         {release[:2]: (20, 20 * release[4]) for release in releases[:3]}
                         | {("claude", "nova"): (0, 0)})
        # a release's turns over its 20 tasks and the 20 of no release, the turn of none over all
        # 80, all the pick's row says; nova's over all too, which only the team's line says
        self.assertEqual(re.findall(r"[Nn]ova ?(\d?) +high.* (\S+) h", shown),
                         [("", "0.5"), ("1", "1.0"), ("2", "1.5"), ("2", "2.5")])
        self.assertIn("80 tasks    100% merged    5.0 h of work a merged task", shown)
        seat, = data["runs"]["seats"]
        self.assertEqual((seat["name"], seat["effort"],
                          seat["checks"], seat["gaps"]), ("nova", "high", 81, 121))


if __name__ == "__main__":
    unittest.main()
