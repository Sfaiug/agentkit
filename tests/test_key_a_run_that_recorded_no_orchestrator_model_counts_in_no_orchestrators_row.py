"""`ak models` counts a task whose first run recorded its orchestrator's name alone, neither its
harness nor model, in no orchestrator's row, yet in its builder's, its reviewer's and the team
line.

Black-box: the program `AK_BIN` names, the tasks and their reviews written into the Home's
history.db as tests/test_key_models_json_counts_tasks_by_team.py writes them; judged by the
output and the exit code.  Fails against /bin/false.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import history, run

MODELS = {"nova": {"harness": "codex", "model": "nova-2", "effort": "high"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "max"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "medium"}}
NAME_ALONE = {"orchestrator_harness": None, "orchestrator_model": None}


class NoRecordedOrchestratorModel(unittest.TestCase):
    def test_only_the_twenty_recorded_runs_count_in_its_row(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, codex="pass")
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"])
        runs = [run(f"fix-{n}", 1, **({} if n < 20 else NAME_ALONE)) for n in range(25)]
        history(home, runs, [(row["run_id"], 1, "medium") for row in runs])

        done = home.ak("models", env={**ENV, "COLUMNS": "120"})
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("Your team   25 tasks    100% merged", done.out)
        self.assertRegex(done.out, r"(?m)^  ● Nova 2 high +20 ")
        self.assertRegex(done.out, r"(?m)^  ■ Bolt 3 max +25 ")
        self.assertRegex(done.out, r"(?m)^  ■ Crux 2 medium +25 ")


if __name__ == "__main__":
    unittest.main()
