"""Your runs counts only the tasks that recorded their builder and reviewer, and no task whose partner
is unknown, or was nobody, as one with others."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_limits_page import MODELS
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
        bolt = {"orchestrator": "bolt", "orchestrator_effort": "max"}
        runs = [run(f"fix-{n}", 1, **bolt, **({} if n < 20 else legacy)) for n in range(25)]
        runs += [run(f"fix-docs-{n}", 1, **bolt, executor_effort="high",
                     reviewer_harness=None, reviewer_model=None) for n in range(20)]
        alone = [run(f"fix-log-{n}", 1, **bolt, executor_effort="low", reviewer=None,
                     no_review=1, rounds_used=0, reviewer_seconds=0) for n in range(20)]
        history(home, runs + alone, [(row["run_id"], 1, "medium") for row in runs])

        term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
        term.open("Your runs")
        shown = term.wait(lambda s: "■ Crux medium" in s and "esc back" in s)
        self.assertRegex(shown, r"(?m)^ *■ Bolt max +20 ")
        self.assertRegex(shown, r"(?m)^ *■ Crux medium +20 ")
        for effort in ("high", "low"):
            self.assertRegex(shown, rf"(?m)^ *□ Bolt {effort} +0 *$")
        term.keys("Down", "Down", "Down", "Down", "Space")
        shown = term.wait(lambda s: "Marked together" in s and "□ Crux medium" in s)
        self.assertRegex(shown, r"(?m)^ *■ Bolt max +20 ")


if __name__ == "__main__":
    unittest.main()
