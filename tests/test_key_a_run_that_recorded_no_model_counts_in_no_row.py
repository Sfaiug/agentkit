"""Your runs and Limits count only the tasks that recorded their builder and reviewer."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_limits_size_table import MODELS, opened
from test_key_models_json_counts_tasks_by_team import history, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class NoRecordedModel(unittest.TestCase):
    def test_only_the_twenty_recorded_runs_count(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS, workers=["bolt"], reviewers=["crux"])
        legacy = {"executor_harness": None, "executor_model": None,
                  "reviewer_harness": None, "reviewer_model": None}
        runs = [run(f"fix-{n}", 1, orchestrator="bolt", orchestrator_effort="max",
                    **({} if n < 20 else legacy)) for n in range(25)]
        history(home, runs, [(row["run_id"], 1, "medium") for row in runs])

        term = opened(self, home, "Review rounds")
        limits = term.wait(lambda s: "rounds  tasks" in s and "100%" in s)
        self.assertRegex(limits, r"(?m)^ +1 +20 +100%")

        term.keys("Escape")
        term.wait(lambda s: "› Limits" in s and "esc back" in s)
        term.keys("Escape")
        term.open("Your runs")
        shown = term.wait(lambda s: "■ Crux medium" in s and "esc back" in s)
        self.assertRegex(shown, r"(?m)^ *■ Bolt max +20 ")
        self.assertRegex(shown, r"(?m)^ *■ Crux medium +20 ")
        term.keys("Down", "Down", "Space")
        shown = term.wait(lambda s: "Marked together" in s and "□ Crux medium" in s)
        self.assertRegex(shown, r"(?m)^ *■ Bolt max +20 ")


if __name__ == "__main__":
    unittest.main()
