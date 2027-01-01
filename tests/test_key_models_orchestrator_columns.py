"""`ak models`'s ORCHESTRATOR table shows `missed asks`, and each orchestrator row of
`ak models --json`'s `own` carries its `checks` and `gaps`: the asks its done checks found missing
per check to a tenth, `-` below 20 checks; a row below 20 tasks shows its tasks alone.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_own_tables.py sets it up,
with `done_checks` in the Home's history.db; judged by the output and exit code.
Fails against /bin/false.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akscreen import ENV
from test_key_models_json_counts_turns_and_done_checks import TABLES
from test_key_models_json_week_meters import HOUR, THEN
from test_key_models_own_tables import MODELS, NOVA, WIDE, home_of


def led_by(name):
    """A team's fields for tasks `name`, a model config.toml no longer holds, orchestrated at
    high, recording the release its seat's checks record (`with_seat_work`)."""
    return {"orchestrator": name, "orchestrator_effort": "high",
            "orchestrator_harness": "codex", "orchestrator_model": name}


def with_seat_work(teams, checks):
    """`home_of(teams)` with done checks, each a job of its own, on the releases their
    orchestrators' tasks record."""
    def ran(name):
        return MODELS.get(name, {"harness": "codex"})["harness"], name

    home = home_of(teams)
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        db.execute(f"CREATE TABLE done_checks ({TABLES['done_checks']}, "
                   "orchestrator_harness, orchestrator_model)")
        db.executemany(
            "INSERT INTO done_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(f"acme-{n}", model, effort, THEN - 20 * HOUR, gaps, *ran(model))
             for n, (model, effort, gaps) in enumerate(checks)])
    return home


def shown(home, columns=WIDE):
    done = home.ak("models", env={**ENV, "COLUMNS": str(columns)})
    assert done.code == 0, done.err
    return done.out.splitlines()


class ModelsOrchestratorColumns(unittest.TestCase):
    def test_missed_asks_shows_for_an_orchestrator_with_enough_checks(self):
        # nova: 66 gaps of 20 jobs; alto: 7 gaps of 20 (exact half-to-even); sage: none of 9;
        # pine's 20 jobs draw no row for its 19 tasks
        checks = ([("nova", "high", 3)] * 14 + [("nova", "high", 4)] * 6
                  + [("alto", "high", 1)] * 7 + [("alto", "high", 0)] * 13
                  + [("sage", "high", 0)] * 9 + [("pine", "high", 3)] * 20)
        teams = [("nova", 20, 20, {}),
                 ("sage", 20, 20, led_by("sage")), ("alto", 20, 20, led_by("alto")),
                 ("pine", 19, 19, led_by("pine"))]
        with with_seat_work(teams, checks) as home:
            wide = shown(home)
            folded = shown(home, 40)
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        at = next(i for i, line in enumerate(wide) if line.startswith("ORCHESTRATOR"))
        row = "20  100% 84–100  ────────━━•"
        self.assertEqual(wide[at:at + 5], [
            f"ORCHESTRATOR{' ' * 13}tasks       merged{' ' * 15}missed asks  time  $",
            f"● {NOVA} high     {row}          3.3     -  -",
            f"○ Alto high{' ' * 17}{row}          0.4     -  -",
            f"○ Sage high{' ' * 17}{row}            –     -  -", ""])
        self.assertIn("  missed asks 3.3  time -  -", folded)
        self.assertEqual({row["model"]: (row["checks"], row["gaps"])
                          for row in json.loads(as_json.out)["own"]["orchestrator"]},
                         {"nova": (20, 66), "alto": (20, 7), "sage": (9, 0), "pine": (20, 60)})


if __name__ == "__main__":
    unittest.main()
