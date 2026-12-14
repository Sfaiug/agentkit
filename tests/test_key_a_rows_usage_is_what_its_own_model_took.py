"""A row of `ak models --json`'s `own` (`your runs`'s) holds, of its tasks' usage in its role,
only what rows naming its own model took, and `team` every model's.  The owner, told on 20 Nov
2026 that a run whose executor changed model mid-run counts under one model: "Fix all four".

Black-box: the program `AK_BIN` names over a Home built as tests/test_key_models_own_tables.py's
`used_home` builds one; judged by the output and the exit code.  Fails against /bin/false.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import history, run
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN
from test_key_models_own_tables import MODELS

LOGINS = {"anthropic": ["default", "second"], "openai": ["default", "second"]}
# Each login's week rises by what one model took on it, so each model fits its own rate:
# (provider, login, points, model, the role of its turn in each task, None for nova's seat)
RAN = [("openai", "default", 20, "bolt-2", "executor"),     # 1 point a task
       ("openai", "second", 40, "anvil-1", "executor"),     # 2 after a handover
       ("anthropic", "default", 30, "nova-7", None),
       ("anthropic", "second", 10, "nova-6", None)]         # the seat's other release


def used_home():
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, {**MODELS, "nova": {**MODELS["nova"], "model": "nova-7"},
                          "bolt": {**MODELS["bolt"], "model": "bolt-2"}},
                   orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                   providers={provider: {"mode": "subscription", "accounts": accounts}
                              for provider, accounts in LOGINS.items()})
    history(home, [run(f"fix-{n}", n / 24) for n in range(20)], [])
    week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
        provider: {"accounts": {account: {"meters": [week]} for account in accounts}}
        for provider, accounts in LOGINS.items()}})
    rows = {"meter_readings": [
        (provider, login, "weekly", used, THEN + DAY, 7 * DAY, THEN - ago * HOUR, "probe",
         "pro", None)
        for provider, login, rose, *_ in RAN for ago, used in ((50, 0), (40, rose))],
        "seat_usage": [(f"claude:{model}", THEN - 45 * HOUR, 100_000, login, model, "nova",
                        "high") for _, login, _, model, role in RAN if role is None],
        "turn_usage": []}
    for _, login, _, model, role in RAN:
        for n in range(20 if role else 0):
            turn = home.path / f".agentkit/runs/fix-{n}/round-1/{role}-{model}"
            turn.mkdir(parents=True)
            (turn / "harness").write_text("codex")
            rows["turn_usage"].append((f"fix-{n}", role, str(turn), login, model,
                                       THEN - 45 * HOUR, 100_000, 0, 0, 0))
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        for table, items in rows.items():
            db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
    return home


class ARowsUsageIsWhatItsOwnModelTook(unittest.TestCase):
    def test_a_row_takes_its_own_model_s_usage_and_the_team_every_model_s(self):
        with used_home() as home:
            done = home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]

        def took(role, model):
            return next(row["usage"][role] for row in own[role] if row["model"] == model)

        # bolt-2's 20 build turns of 1 point, none of anvil-1's 40 after the handovers; nova-7's
        # share of its seat, all its tasks', is its 30 points, none of nova-6's 10
        self.assertEqual((took("executor", "bolt-2"), took("orchestrator", "nova-7")),
                         ({"points": {"openai": {"pro": 20}}, "unrated": 0},
                          {"points": {"anthropic": {"pro": 30}}, "unrated": 0}))
        team = own["team"]["usage"]
        self.assertEqual((team["executor"], team["orchestrator"]),
                         ({"points": {"openai": {"pro": 60}}, "unrated": 0},
                          {"points": {"anthropic": {"pro": 40}}, "unrated": 0}))


if __name__ == "__main__":
    unittest.main()
