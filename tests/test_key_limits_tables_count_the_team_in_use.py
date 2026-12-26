"""The tables under `Review rounds`, `Max lines per executor task` and `Rescoping threshold`
on `config · limits` count the tasks the first line of `your runs` counts for
whom `c`'s marks are for (tests/test_key_your_runs_screen.py): the teams whose builder and
reviewer are marked ones, whoever orchestrated.  Over two reviewers' tasks that differ in rounds,
one reviewer marked, the table under `Review rounds` holds the marked reviewer's tasks alone, as
many as `your runs` counts.

The owner, asked on 8 Dec 2026 whether the Limits tables count those same tasks: "Build it".
Black-box: history.db rows in the Home, `AK_BIN` in a person's terminal
(tests/fixtures/akterm.py), its harnesses the fakes of tests/fixtures/fakeadapter.py, judged by
the screen without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_limits_rounds_table import HEADING
from test_key_limits_size_table import MODELS, drawn, opened
from test_key_models_json_counts_tasks_by_team import history, run

# (reviewer, tasks, rounds), each built by bolt: crux's two passed in one round, and echo's
# three, echo marked nowhere, went four
TASKS = [("crux", 2, 1), ("echo", 3, 4)]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsTablesCountTheTeamInUse(unittest.TestCase):
    def test_review_rounds_counts_the_marked_reviewers_tasks_as_your_runs_does(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS, workers=["bolt"], reviewers=["crux"])
        names = [(f"fix-{reviewer}-{n}", reviewer, rounds)
                 for reviewer, tasks, rounds in TASKS for n in range(tasks)]
        history(home, [run(name, 1 + at / 10, reviewer=reviewer, rounds_used=rounds)
                       for at, (name, reviewer, rounds) in enumerate(names)],
                [(name, at, "medium") for name, _, rounds in names
                 for at in range(1, rounds + 1)])
        term = opened(self, home, "Review rounds")
        term.wait(drawn(["rounds  tasks       merged  merged by then  building  reviewing  own tests  waiting  usage",
                         "1           2  100% 34–100            100%     1.0 h      0.5 h      0.2 h    1.0 h      -"],
                        HEADING))
        term.keys("Escape")
        term.wait(lambda screen: "› Limits" in screen and "esc back" in screen)
        term.keys("Escape")
        term.open("Your runs")
        shown = term.wait(lambda screen: "Your team now:" in screen and "esc back" in screen)
        self.assertIn("Your team now: 2 tasks", [line.strip() for line in shown.split("\n")])


if __name__ == "__main__":
    unittest.main()
