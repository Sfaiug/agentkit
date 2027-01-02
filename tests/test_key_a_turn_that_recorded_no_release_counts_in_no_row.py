"""A done check that recorded no release counts in no orchestrator row, only its seat's."""

from contextlib import closing
import json
import re
import sqlite3
import unittest

from fixtures.akscreen import ENV
from test_key_models_json_counts_turns_and_done_checks import TABLES
from test_key_models_json_week_meters import THEN
from test_key_models_own_tables import WIDE, home_of


class UnrecordedRelease(unittest.TestCase):
    def test_only_the_recorded_checks_count_in_the_row(self):
        release = ("claude", "nova-7")
        teams = [("now", 20, 20, {"orchestrator_harness": release[0],
                                  "orchestrator_model": release[1]})]
        # (seconds, gaps, release): seat nova's 20 turns and checks of nova-7, then 30 of no
        # model, half of them on a harness that picked one
        work = ([(60, 0, release)] * 20 + [(600, 3, ("claude", None))] * 15
                + [(600, 3, (None, None))] * 15)
        kept = {"nova-7": {"harness": release[0], "model": release[1]}}
        with home_of(teams, kept=kept) as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute(f"CREATE TABLE seat_turns ({TABLES['seat_turns']})")
                db.execute("CREATE TABLE seat_turn_models (event PRIMARY KEY, harness, model)")
                db.execute(f"CREATE TABLE done_checks ({TABLES['done_checks']}, "
                           "orchestrator_harness, orchestrator_model)")
                for n, (seconds, gaps, ran) in enumerate(work):
                    db.execute("INSERT INTO seat_turns VALUES "
                               "(?, 'acme', ?, ?, 'default', 'nova', 'high')",
                               (f"claude:turn-{n}", THEN, seconds))
                    db.execute("INSERT INTO seat_turn_models VALUES (?, ?, ?)",
                               (f"claude:turn-{n}", *ran))
                    db.execute("INSERT INTO done_checks VALUES (?, 'nova', 'high', ?, ?, ?, ?)",
                               (f"acme-{n}", THEN, gaps, *ran))     # each a job of its own
            shown = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
            done = home.ak("models", "--json", env=ENV)
        self.assertEqual((shown.code, done.code), (0, 0), shown.err + done.err)
        # the cells from the right edge, under the headings that stand over them
        heads, row = ([cell for cell in re.split(r"\s{2,}", line) if cell][::-1]
                      for line in shown.out.splitlines()
                      if line.startswith(("  orchestrates", "  ○ Nova 7 ")))
        cells = dict(zip(heads, row))
        self.assertEqual(cells["missed asks"], "0.0")
        # no other row counts any; the seat's own row still counts every one, as it did
        data = json.loads(done.out)
        self.assertEqual([(row["model"], row["checks"])
                          for row in data["own"]["orchestrator"] if row["checks"]],
                         [("nova-7", 20)])
        seat, = data["runs"]["seats"]
        self.assertEqual((seat["name"], seat["effort"], seat["checks"],
                          seat["gaps"]), ("nova", "high", 50, 90))


if __name__ == "__main__":
    unittest.main()
