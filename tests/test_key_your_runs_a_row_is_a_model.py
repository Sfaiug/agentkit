"""On `config · your runs`, a row is the harness and model its runs ran at an effort, labelled as
the screens label that model (`config.model_label`), not the config.toml name it ran under: tasks
under one name that ran two models are two rows, tasks under two names that ran one model at one
effort are one row, and a run that recorded no model counts as the model config.toml holds under
its name now.  The page opens with the models of whom `c`'s marks are for marked; Space flips
each row's model, `config · limits` counts the same team, and `ak models --json`'s `own` carries
each row's `harness` and `model`.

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
from fixtures.akboards import ENV, boards, lines
from fixtures.akterm import SERVER, Terminal
from test_key_limits_size_table import drawn
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_own_tables import NOTE_100
from test_key_your_runs_screen import HEAD, KEYS, body_lines, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100

MODELS = {"lead": {"harness": "claude", "model": "lead-1", "effort": "high"},
          "builder": {"harness": "codex", "model": "nova-3", "effort": "max"},
          "critic": {"harness": "codex", "model": "crux-2", "effort": "medium"}}
BASE = {"orchestrator": "lead", "orchestrator_effort": "high",
        "orchestrator_harness": "claude", "orchestrator_model": "lead-1",
        "executor_effort": "max", "reviewer": "critic",
        "reviewer_harness": "codex", "reviewer_model": "crux-2"}
# builder ran 20 tasks as nova-2 (10 live), 20 as nova-3 (all live) and 5 with none recorded (all
# live); spare ran 20 as nova-3 (all live).  config.toml holds builder as nova-3.
GROUPS = [("old", 20, 10, {"executor": "builder", "executor_harness": "codex",
                           "executor_model": "nova-2"}),
          ("new", 20, 20, {"executor": "builder", "executor_harness": "codex",
                           "executor_model": "nova-3"}),
          ("none", 5, 5, {"executor": "builder", "executor_harness": None,
                          "executor_model": None}),
          ("spare", 20, 20, {"executor": "spare", "executor_harness": "codex",
                             "executor_model": "nova-3"})]
ROUNDS_HEAD = ("What your tasks took, by the review rounds they went through · last 30 days",)


def make_home():
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, MODELS, orchestrator="lead", workers=["builder"], reviewers=["critic"])
    runs = [run(f"fix-{tag}-{n}", (at * 30 + n) / 100, **BASE, **fields,
                **({} if n < live else FAILED))
            for at, (tag, tasks, live, fields) in enumerate(GROUPS) for n in range(tasks)]
    reviews = [(f"fix-{tag}-{n}", 1, "medium", "PASS" if n < live else "FAIL", 0 if n < live else 2)
               for tag, tasks, live, _ in GROUPS for n in range(tasks)]
    history(home, runs, reviews)
    return home


def expected(lead, total, live, work, wait, nova2_mark, note):
    """The page on 100 cells for `total` tasks (`live` live) with `nova2_mark` on Nova 2 max."""
    rate = f"{round(100 * live / total)}% {'92–100' if total == 45 else '74–91'}"
    issues = "0.0" if total == 45 else "0.3"
    false_alarms = "-" if total == 45 else "0%"
    return [
        f"{lead}: {live} of {total} tasks went live, {work} of work and {wait} of wait per task "
        "live",
        "",
        "ORCHESTRATOR     tasks    went live  in the end  answers in  left out   work   wait  usage",
        f"● Lead 1 high       {total}  {rate:>11}           -           -         -"
        f"  {work}  {wait}      -",
        "",
        "BUILDER          tasks    went live  passed 1st review  reviews   work   wait  usage",
        "■ Nova 3 max        45  100% 92–100               100%      1.0  1.5 h  1.2 h      -",
        f"{nova2_mark} Nova 2 max        20    50% 30–70                50%      1.0"
        "  3.0 h  2.5 h      -",
        "",
        "REVIEWER         tasks    went live  issues  false alarms   work   wait  usage",
        f"■ Crux 2 medium     {total}  {rate:>11}     {issues}  {false_alarms:>12}"
        f"  {work}  {wait}      -",
        "", *note,
    ]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsARowIsAModel(unittest.TestCase):
    def setUp(self):
        self.home = make_home()
        self.addCleanup(self.home.close)

    def test_your_runs_lists_one_row_per_model_and_marks_by_model(self):
        term = Terminal(self.home, size=(100, 30), env=ENV)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "esc back" in s and "Nova 2 max" in s))
        self.assertTrue(shown[0].startswith(HEAD), shown[0])
        self.assertEqual((body_lines(shown), last_line(shown)), (
            expected("Your team now", 45, 45, "1.5 h", "1.2 h", "□", NOTE_100), KEYS))
        # marking Nova 2 max adds its 20 tasks (10 live) to the first line, orchestrator and
        # reviewer
        term.keys("Down", "Down", "Space")
        after = lines(term.wait(lambda s: "Marked together:" in s and "55 of 65" in s))
        self.assertEqual(body_lines(after), expected(
            "Marked together", 65, 55, "1.8 h", "1.5 h", "■", MARKED_NOTE_100))

    def test_limits_and_models_json_agree_on_each_rows_model(self):
        # Limits counts the same 45 tasks of Nova 3 max, not Nova 2 max's 20
        term = Terminal(self.home, size=(100, 30), env=ENV)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Limits")
        term.keys(*["Down"] * 8)
        term.wait("› Limits")
        term.keys("Enter")
        term.wait("› Review rounds")
        term.wait(drawn(["rounds  tasks  went live   time  usage",
                         "1          45       100%  2.8 h      -"], ROUNDS_HEAD))
        # `ak models --json` carries each row's harness and model
        self.home.write(".agentkit/state/boards.json", boards())
        done = self.home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        own = json.loads(done.out)["own"]
        self.assertEqual(own["team"]["tasks"], 45)
        self.assertEqual(
            [{k: r[k] for k in ("harness", "model", "effort", "in_use", "tasks")}
             for r in own["executor"]],
            [{"harness": "codex", "model": "nova-3", "effort": "max", "in_use": True, "tasks": 45},
             {"harness": "codex", "model": "nova-2", "effort": "max", "in_use": False,
              "tasks": 20}])
        self.assertEqual(
            [{k: r[k] for k in ("harness", "model", "effort", "in_use", "tasks")}
             for r in own["orchestrator"]],
            [{"harness": "claude", "model": "lead-1", "effort": "high", "in_use": True,
              "tasks": 45}])
        self.assertEqual(
            [{k: r[k] for k in ("harness", "model", "effort", "in_use", "tasks")}
             for r in own["reviewer"]],
            [{"harness": "codex", "model": "crux-2", "effort": "medium", "in_use": True,
              "tasks": 45}])


if __name__ == "__main__":
    unittest.main()
