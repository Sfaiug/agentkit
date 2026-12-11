"""`ak models` prints each role's models by the tasks they did with the team now alone (tests/
test_key_models_own_tables.py): with no task yet, the models it uses; `--json` gives ak's own
numbers per configured model, tasks, role tables, week meters and plan prices, ranking no model.

Black-box: the program `AK_BIN` names; judged by the output and exit code.  Fails against
/bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akboards import ENV

# On 100 cells the three tables fit as columns
OWN = ["Your team now has no task yet", "",
       "ORCHESTRATOR      tasks  went live  in the end  answers in  left out  work  wait  usage",
       "● Acme Mid 5 low      0", "",
       "BUILDER           tasks  went live  passed 1st review  reviews  work  wait  usage",
       "■ Acme Mid 5 low      0", "■ Bolt 3 low          0", "",
       "REVIEWER          tasks  went live  issues  false alarms  work  wait  usage",
       "■ Acme Mid 5 low      0", "■ Bolt 3 low          0", "",
       "tasks: builders with the reviewers you use now, reviewers with the builders, "
       "orchestrators with",
       "both, at no other effort · went live: then its true rate, 95% sure",
       "in the end: what its tasks were for that went live, by any task written for it",
       "answers in: half its turns take no longer",
       "left out: what you asked for that a finished job lacked, per check · "
       "reviews and issues: per task",
       "work: building and reviewing, wait: the task's own checks and waiting",
       "work, wait and usage: per task that went live, "
       "usage also as a share of one login's week on its plan"]


class ModelsCommand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "acme-mid-5\tAcme Mid 5\tlow medium high xhigh max\n")
        fakes["codex"].answer("models", "bolt-3\tBolt 3\tlow medium high\ncrux-2\tCrux 2\tlow\n")
        akconfig.write(home, {"mid": {"harness": "claude", "model": "acme-mid-5", "effort": "low"},
                              "bolt": {"harness": "codex", "model": "bolt-3", "effort": "low"}})

    def models(self, *args):
        done = self.home.ak("models", *args, env={**ENV, "COLUMNS": "100"})
        self.assertEqual(done.code, 0, done.err)
        return done.out

    def test_each_role_s_models_by_their_tasks_alone(self):
        self.assertEqual(self.models().splitlines(), OWN)

    def test_json_gives_ak_s_own_numbers_and_ranks_no_model(self):
        found = json.loads(self.models("--json"))
        # Subscription measurements, the tasks by team (tests/
        # test_key_models_json_counts_tasks_by_team.py), each role's rows of them
        # (tests/test_key_models_json_own_rows.py), what the plans' week meters rose (tests/
        # test_key_models_json_week_meters.py) and each plan's monthly price (tests/
        # test_key_models_json_money.py) have their own keys.
        self.assertEqual(sorted(found.keys() - {"usage", "task_usage", "runs", "own",
                                                "week_meters", "money"}), ["live"])
        self.assertEqual(found["live"], {name: dict.fromkeys(("orchestrate", "execute", "review"))
                                         for name in ("mid", "bolt")})


if __name__ == "__main__":
    unittest.main()
