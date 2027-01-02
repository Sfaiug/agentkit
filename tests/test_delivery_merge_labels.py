"""A merge counts before live confirmation."""

from contextlib import closing
import json
import sqlite3
import unittest

from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_limits_page import MODELS
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN
from test_key_models_orchestrator_columns import shown


def paid_home(case, settings, runs, reviews, paid, model="bolt-3"):
    """A Home of its own holding `runs` and `reviews` (`history`), `paid` building 12 points of
    ChatGPT Pro on `model`, unless given another than its run recorded (a handover), its
    config.toml setting `settings`."""
    home = Home()
    case.addCleanup(home.close)
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, MODELS, settings=settings,
                   providers={"openai": {"mode": "subscription", "accounts": ["default"]}})
    history(home, runs, reviews)
    week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
        "openai": {"accounts": {"default": {"meters": [week]}}}}})
    turn = home.path / f".agentkit/runs/{paid}/round-1/executor-default"
    turn.mkdir(parents=True)
    (turn / "harness").write_text("codex")
    used = {"meter_readings": [("openai", "default", "weekly", used, THEN + DAY, 7 * DAY,
                                THEN - ago * HOUR, "probe", "pro", None)
                               for ago, used in ((50, 0), (40, 12))],
            "turn_usage": [(paid, "executor", str(turn), "default", model, THEN - 45 * HOUR,
                            100_000, 0, 0, 0)]}
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        for table, items in used.items():
            db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
    return home


class DeliveryMergeLabels(unittest.TestCase):
    def test_merges_and_usage_across_attempts(self):
        # Line 0 gets a new task, line 1 a relaunch, line 2 never merges, line 3 merges twice.
        runs = [run(f"fix-{n}", 3, session="acme", plan_line=f"Line {n}", live_at=None,
                    **(FAILED if n < 3 else {})) for n in range(20)]
        runs += [run("retry", 2, session="acme", plan_line="Line 0"),
                 run("relaunch", 2, change="fix-1"),
                 run("another", 1, session="acme", plan_line="Line 3")]
        reviews = [(r["run_id"], 1, "medium", r["verdict"], 0) for r in runs]
        home = paid_home(self, {}, runs, reviews, "fix-2", model="bolt")

        result = home.ak("models", "--json", env=ENV)
        self.assertEqual(result.code, 0, result.err)
        row, = [r for r in json.loads(result.out)["own"]["orchestrator"] if r["tasks"]]
        self.assertEqual((row["tasks"], row["live"]), (22, 20))

        # All 12 points of usage came from the unsuccessful task. Divide by the 20 merges.
        for width, builder, reviewer in ((40, "91% $0.28", "91% –"),
                                         (120, "1.2 h $0.28", "0.6 h –")):
            lines = shown(home, width)
            with self.subTest(width=width):
                self.assertTrue(all(len(line) <= width for line in lines), lines)
                text = " ".join(" ".join(lines).split())
                self.assertIn("22 tasks 91% merged 1.8 h of work and $0.28 a merged task", text)
                self.assertIn(builder, text)
                self.assertIn(reviewer, text)
                self.assertNotIn("went live", text)
                self.assertNotIn("per task live", text)


if __name__ == "__main__":
    unittest.main()
