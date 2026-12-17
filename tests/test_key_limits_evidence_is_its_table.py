"""The pointed limit says what it means and draws its table. Only task tables get a note
saying whose tasks they count. The old sentences predicting what your runs would have done
at that limit counted finished runs where the table counts tasks. At 0 one sentence after
the meaning, before the table, says what off does, and counts no run.

The owner, asked on 1 Dec 2026 whether those sentences stay: "Remove them".  Black-box:
history.db's `runs` and `reviews` rows of the last 30 days written into the Home, then the
program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its harnesses the
fakes of tests/fixtures/fakeadapter.py, judged by the screen.  The terminal has no colour
(NO_COLOR).  This test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import textwrap
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_models_json_counts_tasks_by_team import FAILED, history, run

# The tables count tasks of marked builders and reviewers.
MODELS = {"bolt": {"harness": "claude", "effort": "max"},
          "crux": {"harness": "codex", "effort": "medium"}}

# Three tasks and an orchestrator's own change. Only fix-cache took extra rounds, three
# past its recorded limit of one. fix-docs' five first-review issues stay under the rescoping
# threshold: its `in all` row marked `at or over` would leave 100 cells no room for the columns.
RUNS = [run("fix-api", 1, first_review_lines=40),
        run("fix-cache", 2, first_review_lines=350, rounds_used=4,
            policy='{"review_rounds": 1, "extra_rounds": 3}'),
        run("fix-docs", 3, first_review_lines=120, **FAILED),
        run("pr-api", 1, kind="seat PR", change="acme/api#1", first_review_lines=60)]
REVIEWS = [("fix-api", 1, "medium"), ("fix-cache", 1, "medium", "FAIL", 2),
           ("fix-cache", 2, "medium", "FAIL", 1), ("fix-cache", 3, "medium", "FAIL", 1),
           ("fix-cache", 4, "medium"), ("fix-docs", 1, "medium", "FAIL", 5)]
# Each limit with a table, in the page's order: its row, ak's default, what it means, its
# table's heading, what off does, and its table over RUNS at the default
LIMITS = {
    "review_rounds": (
        "Review rounds", 3,
        "The review rounds a change has before it goes back to its orchestrator to split or "
        "re-scope.", "Time and usage per merged task, by review rounds",
        "Off: no reviewer, so a change lands when its checks pass.",
        ["rounds  tasks       merged  merged by then  building  reviewing  own tests  waiting  usage",
         "1           2     50% 9–91             33%     2.0 h      1.0 h      0.5 h    2.0 h      -",
         "4           1  100% 21–100             67%     1.0 h      0.5 h      0.2 h    1.0 h      -  over"]),
    "executor_lines": (
        "Max lines per executor task", 300, "The most added lines a first review reads.",
        "Time and usage per 100 lines in merged tasks",
        "Off: executors build nothing.",
        ["lines    tasks       merged               building  reviewing  own tests  waiting  usage",
         "1–100        1  100% 21–100  ──━━━━━━━━•     2.5 h      1.2 h      0.6 h    2.5 h      -",
         "101–200      1      0% 0–79  •━━━━━━━━──     1.0 h      0.5 h      0.2 h    1.0 h      -  in all",
         "301–400      1  100% 21–100  ──━━━━━━━━•     0.3 h      0.1 h      0.1 h    0.3 h      -  over"]),
    "orchestrator_lines": (
        "Max lines per orchestrator task", 50, "The most added lines an orchestrator builds.",
        "Time and usage per 100 lines in your own merged changes",
        "Off: orchestrators build nothing themselves.",
        ["lines  changes       merged               fixing  reviewing  own tests  waiting  usage",
         "51–75        1  100% 21–100  ──━━━━━━━━•   1.7 h      0.8 h      0.4 h    1.7 h      -  over"]),
    "extra_rounds": (
        "Extra rounds with one or two findings left", 2,
        "The further review rounds a change has while its last review left one or two blocking "
        "findings.", "Time and usage per merged task, by extra review rounds",
        "Off: a change has no further round, however few findings are left.",
        ["rounds  tasks       merged  merged by then  building  reviewing  own tests  waiting  usage",
         "3           1  100% 21–100            100%     1.0 h      0.5 h      0.2 h    1.0 h      -  over"]),
    "rescope_findings": (
        "Rescoping threshold", 6,
        "Before the first recorded task PASS, count distinct blocking proofs. At or above the "
        "threshold, a fix needs an ordinary round left. From round two it also needs fewer proofs "
        "than last round and a passing replay. After that PASS and on your own PRs, count blocking findings.",
        "Time and usage per merged task, by first-review issues",
        "Off: no stop for rescoping.",
        ["issues  tasks       merged  in first run  building  reviewing  own tests  waiting  usage",
         "0           1  100% 21–100          100%     1.0 h      0.5 h      0.2 h    1.0 h      -",
         "2           1  100% 21–100          100%     1.0 h      0.5 h      0.2 h    1.0 h      -",
         "5           1      0% 0–79            0%     1.0 h      0.5 h      0.2 h    1.0 h      -  in all"])}
ROWS = tuple(row[0] for row in LIMITS.values())
TASK_NOTE = ("tasks: built by Bolt max or Crux medium, reviewed by Bolt max or Crux medium, "
             "whoever planned")


def stands(key, held, runs=True, table=None):
    """A test of the screen: `key`'s row pointed at `held`, and under the rows, word for word,
    its meaning, at 0 what off does, then its table (by default over RUNS) or just its heading,
    and only the task tables' note before the key line."""
    name, _, meaning, heading, off, sample = LIMITS[key]
    if table is None:
        table = sample
    lit = f"› {name:<{max(map(len, ROWS))}}  {'off' if held == 0 else f'◂ {held} ▸'}"
    if held == 0 and key != "extra_rounds":
        table = [line.removesuffix("over").rstrip() for line in table]
    said = [*textwrap.wrap(meaning, 98), *[off] * (held == 0), "",
            f"{heading} · {'last 30 days' if runs else 'none yet'}", *["", *table] * runs]
    if key != "orchestrator_lines":
        said += ["", TASK_NOTE]

    def test(screen):
        shown = [line.rstrip() for line in screen.split("\n")]
        names = [at for at, line in enumerate(shown) if line[2:].startswith(ROWS)]
        keys = [at for at, line in enumerate(shown) if "←→ value" in line]
        return (bool(names and keys) and any(line.startswith(lit) for line in shown)
                and "\n".join(shown[names[-1] + 1:keys[0]]).strip("\n")
                == "\n".join(f"  {line}".rstrip() for line in said))
    return test


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EvidenceIsItsTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")
        # first, so each run records the harness and model of the marks its tables count
        akconfig.write(cls.home, MODELS)
        history(cls.home, RUNS, REVIEWS)

    def pointed(self, key, held):
        """`config · limits` from `c` over a config.toml setting `key` to `held`, in a window of
        its own, the pointer on its row."""
        akconfig.write(self.home, MODELS, settings={key: held})
        term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["j"] * 7)     # Limits is the eighth row, the two models first.
        term.wait("› Limits")
        term.keys("Enter")
        term.wait("←→ value")
        term.keys(*["j"] * ROWS.index(LIMITS[key][0]))
        return term

    def test_each_limit_says_what_it_means_then_draws_its_table_with_only_the_task_note(self):
        for key, (_, default, *_) in LIMITS.items():
            for held in (default, 0):
                with self.subTest(key=key, held=held):
                    self.pointed(key, held).wait(stands(key, held))


if __name__ == "__main__":
    unittest.main()
