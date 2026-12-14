"""On `config · your runs` a row is the harness and model its runs ran at an effort, under that
model's label. A harness alone is the model that harness picked, under the name, whatever
config.toml's entry of the name runs now. A name alone has no worker model. The page opens with
the model of `c`'s marks marked, Space on another adds its tasks to the first line, and
`ak models --json`'s `own` rows carry each row's harness and model.

Black-box: `AK_BIN` in a terminal over a history.db, with a dead proxy, as
tests/test_key_your_runs_screen.py runs it; fails against /bin/false.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import history, run

MODELS = {"lead": {"harness": "claude", "model": "lead-1"},
          "builder": {"harness": "codex", "model": "nova-3", "effort": "max"},
          "critic": {"harness": "codex", "model": "crux-2", "effort": "medium"}}
# (name, harness, model, tasks): 35 count as nova-3, and 5 recording only their harness as
# codex's pick.
BUILT = [("builder", "codex", "nova-2", 20), ("builder", "codex", "nova-3", 15),
         ("builder", "codex", None, 5),
         ("builder", None, None, 5), ("spare", "codex", "nova-3", 20)]


def builders(shown):
    """The BUILDER table's rows to their tasks, split."""
    at = next(i for i, line in enumerate(shown) if line.startswith("BUILDER"))
    return [line.split()[:5] for line in shown[at + 1:shown.index("", at)]]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsARowIsAModel(unittest.TestCase):
    def test_a_row_is_the_model_its_runs_ran(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS, orchestrator="lead", workers=["builder"],
                       reviewers=["critic"])
        history(home, [run(f"fix-{at}-{n}", n / 100, orchestrator="lead", executor=name,
                           executor_harness=harness, executor_model=model, reviewer="critic")
                       for at, (name, harness, model, tasks) in enumerate(BUILT)
                       for n in range(tasks)], [])
        term = Terminal(home, size=(100, 40), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "esc back" in s and "Nova 2 max" in s))
        self.assertTrue(shown[2].startswith("Your team now: 35 of 35 tasks merged"), shown[2])
        self.assertEqual(builders(shown), [["■", "Nova", "3", "max", "35"],
                                           ["□", "Nova", "2", "max", "20"]])
        # Space on Nova 2 max, the second row under the orchestrator's, counts its tasks too
        term.keys("Down", "Down", "Space")
        shown = lines(term.wait(lambda s: "■ Nova 2 max" in s and "Marked together" in s))
        self.assertTrue(shown[2].startswith("Marked together: 55 of 55 tasks merged"),
                        shown[2])
        done = home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual([{key: row[key] for key in ("harness", "model", "tasks")}
                          for row in json.loads(done.out)["own"]["executor"]],
                         [{"harness": "codex", "model": "nova-3", "tasks": 35},
                          {"harness": "codex", "model": "nova-2", "tasks": 20},
                          {"harness": "codex", "model": "builder", "tasks": 5}])


if __name__ == "__main__":
    unittest.main()
