"""Your runs marks a builder's usage that leaves out a hundredth of its tokens or more, until its
second login's meters give its model a rate there."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import lines
from test_key_models_json_counts_tasks_by_team import history, run
import test_key_models_json_run_usage as run_usage
from test_key_models_json_week_meters import ENV, WeekMeters
import test_key_your_runs_screen as screen


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class UsageSaysWhatItLeavesOut(WeekMeters):
    turn = run_usage.ModelsJsonRunUsage.turn

    def test_usage_marks_only_an_amount_missing_a_hundredth_of_its_tokens(self):
        tasks = [run(f"fix-api-{n}", 8, executor="anvil", executor_effort="high",
                     reviewer="bolt", orchestrator="anvil") for n in range(20)]
        history(self.home, tasks, [])
        self.read(50, 0)
        self.turn(45, (100_000, 0, 0, 0), run_id="fix-api-0", model="anvil")
        self.read(40, 20)
        self.turn(10, (100_000, 0, 0, 0), run_id="fix-api-1", model="anvil", account="second")
        # a login never read, whose tokens are one short of a hundredth of the 202,020 in all
        self.turn(10, (2_020, 0, 0, 0), run_id="fix-api-2", model="anvil", account="third")
        public = self.answer(run_usage.TABLES)["runs"]["usage"]["executor"]
        self.assertEqual(public, {"points": {"acme": {"Max": 20}}, "unrated": 102_020})

        term, _ = screen.YourRunsScreen.open_c(self, size=(120, 45))
        term.keys("Escape")
        term.open("Your runs")

        def page():
            return lines(term.wait(screen.your_runs_drawn))

        def builder(shown):
            return next(line for line in shown if "■ Anvil" in line)

        partial = page()
        self.assertRegex("\n".join(partial), r"   building 1\.0%\*   ")
        self.assertRegex(builder(partial), r"\s1\.0%\*$")
        # said once, under the tables
        self.assertEqual(screen.body_lines(partial)[-4:], [
            "", "  * Usage leaves out tokens with no rate yet for Anvil.",
            "", "  no amount: no price in US dollars for Acme · Max (c, Subscriptions)"])
        self.assertEqual("".join(partial).count("leaves out"), 1)

        # Readings of the second login now fit its ten points.
        term.keys("Escape")
        term.wait("Your runs")
        self.read(12, 0, account="second")
        self.read(8, 10, account="second")
        path = self.home.path / ".agentkit/history.db"
        path.chmod(0o644)
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany("INSERT INTO meter_readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           self.rows["meter_readings"][-2:])
        (self.home.path / ".agentkit/state/your-runs.json").unlink(missing_ok=True)  # reopen recounts
        term.keys("Enter")
        complete = page()
        self.assertRegex(builder(complete), r"\s1\.5%$")
        self.assertNotIn("*", "".join(complete))

        # one token more makes the hundredth
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE turn_usage SET input = input + 1 WHERE account = 'third'")
        shown = self.home.ak("models", env=ENV).out
        self.assertRegex(builder(shown.splitlines()), r"\s1\.5%\*$")
        self.assertEqual(shown.count("* Usage leaves out tokens with no rate yet for Anvil."), 1)


if __name__ == "__main__":
    unittest.main()
