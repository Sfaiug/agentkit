"""`ak models`'s `orchestrates` table shows `missed asks`, and each orchestrator row of
`ak models --json`'s `own` carries its `checks` and `gaps`: the asks its done checks found missing
per job to a tenth, `–` below 10 jobs; a row below 20 tasks shows its tasks alone.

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
    """A team's fields for tasks `name`, a model kept beside MODELS, orchestrated at
    high, recording the release its seat's checks record (`with_seat_work`)."""
    return {"orchestrator": name, "orchestrator_effort": "high",
            "orchestrator_harness": "codex", "orchestrator_model": name}


def with_seat_work(teams, checks):
    """`home_of(teams)` with done checks, each a job of its own, on the releases their
    orchestrators' tasks record."""
    def ran(name):
        return MODELS.get(name, {"harness": "codex"})["harness"], name

    home = home_of(teams, kept={name: {"harness": "codex", "model": name}
                                for name, *_ in teams if name not in MODELS})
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
            as_json = home.ak("models", "--json", env=ENV)
        self.assertEqual(as_json.code, 0, as_json.err)
        at = next(i for i, line in enumerate(wide) if line.startswith("  orchestrates"))
        self.assertEqual([" ".join(line.split()) for line in wide[at + 1:at + 4]], [
            f"{name} high 20 ━━━━━━━━━━ 100% {missed} – –"
            for name, missed in ((f"● {NOVA}", 3.3), ("○ Alto", 0.4), ("○ Sage", "–"))])
        self.assertEqual({row["model"]: (row["checks"], row["gaps"])
                          for row in json.loads(as_json.out)["own"]["orchestrator"]},
                         {"nova": (20, 66), "alto": (20, 7), "sage": (9, 0), "pine": (20, 60)})


if __name__ == "__main__":
    unittest.main()
