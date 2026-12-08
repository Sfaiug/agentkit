"""`ak models --json` names each role of a team (`runs.teams`), beside its name and effort, by the
harness and model id its first run's row holds, none where the row holds none (a run from before
ak recorded them, or a model its harness picks): tasks whose first runs agree in every role's
name and effort but not in a role's harness or model are teams of their own, each counting its
own tasks, so a name that ran one model last week and another this week is two teams.  Their
crew (`runs.crews`), what the screens read, names each role by name and effort alone and counts
the tasks of all of them.

Black-box: the program `AK_BIN` names, set up and its history written as
tests/test_key_models_json_counts_tasks_by_team.py does; judged by the output and exit code.
Fails against /bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_key_models_json_counts_tasks_by_team import counted, run

# what every run's row holds of its roles' harnesses and models, but the builder's model
RECORDED = {"orchestrator_harness": "claude", "orchestrator_model": "lead-1",
            "executor_harness": "codex", "reviewer_harness": "opencode",
            "reviewer_model": "crux-2"}


class ModelsJsonNamesEachRolesModel(unittest.TestCase):
    def test_one_builder_of_two_models_and_of_none_is_three_teams(self):
        runs = [run("fix-api", 3, executor_model="nova-2", **RECORDED),
                run("fix-docs", 2, executor_model="nova-3", **RECORDED),
                run("fix-cache", 1, executor_model=None, **RECORDED)]
        done = counted(runs, [(row["run_id"], 1, "medium") for row in runs])
        self.assertEqual(done.code, 0, done.out + done.err)
        found = json.loads(done.out)["runs"]
        self.assertEqual(
            [{key: crew[key] for key in ("orchestrator", "executor", "reviewer", "tasks")}
             for crew in found["crews"]],
            [{"orchestrator": {"name": "nova", "effort": "high"},
              "executor": {"name": "bolt", "effort": "max"},
              "reviewer": {"name": "crux", "effort": "medium"}, "tasks": 3}])
        self.assertCountEqual(
            [{key: team[key] for key in ("orchestrator", "executor", "reviewer", "tasks")}
             for team in found["teams"]],
            [{"orchestrator": {"name": "nova", "effort": "high",
                               "harness": "claude", "model": "lead-1"},
              "executor": {"name": "bolt", "effort": "max", "harness": "codex", "model": model},
              "reviewer": {"name": "crux", "effort": "medium",
                           "harness": "opencode", "model": "crux-2"},
              "tasks": 1} for model in ("nova-2", "nova-3", None)])


if __name__ == "__main__":
    unittest.main()
