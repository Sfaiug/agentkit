"""Every Limits table counts the tasks `your runs`' team line counts, with no extra row for
tasks that ran with no reviewer while a reviewer is marked, and no `or none` in its note.

The owner, asked on 8 Dec 2026 whether the Limits tables count those same tasks: "Build it".
Black-box: history.db rows in the Home, `AK_BIN` in a person's terminal
(tests/fixtures/akterm.py), judged by the screen without colour; it fails against `/bin/false`.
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

REVIEWED = [run(f"fix-api-{n}", 1 + n / 100) for n in range(20)]
UNREVIEWED = [run(f"fix-docs-{n}", 2 + n / 100, reviewer=None, no_review=1, rounds_used=0,
                  reviewer_seconds=0) for n in range(5)]
REVIEWS = [(row["run_id"], 1, "medium") for row in REVIEWED]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsCountsTheTasksYourRunsCounts(unittest.TestCase):
    def check(self, reviewers, table, note, total):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        path = akconfig.write(home, MODELS, workers=["bolt"], reviewers=reviewers)
        if not reviewers:
            path.write_text(path.read_text().replace("[defaults]\n",
                                                     "[defaults]\nreviewers = []\n"))
        history(home, REVIEWED + UNREVIEWED, REVIEWS)
        term = opened(self, home, "Review rounds")
        shown = term.wait(drawn(table, HEADING))
        self.assertIn(f"  {note}", [line.rstrip() for line in shown.splitlines()])
        term.keys("Escape")
        term.wait(lambda screen: "› Limits" in screen and "esc back" in screen)
        term.keys("Escape")
        term.open("Your runs")
        shown = term.wait(lambda screen: "Your team now:" in screen and "esc back" in screen)
        self.assertTrue(any(line.strip().startswith(f"Your team now: {total} of {total} tasks")
                            for line in shown.splitlines()), shown)

    def test_marked_reviewer_excludes_tasks_that_ran_with_no_reviewer(self):
        self.check(
            ["crux"],
            ["rounds  tasks       merged  merged by then  building  reviewing  own tests  waiting  usage",
             "1          20  100% 84–100            100%     1.0 h      0.5 h      0.2 h    1.0 h      -"],
            "tasks: built by Bolt max, reviewed by Crux medium, whoever planned", 20)

    def test_no_marked_reviewer_counts_tasks_that_ran_with_no_reviewer_on_both_pages(self):
        self.check(
            [],
            ["rounds  tasks       merged  merged by then  building  reviewing  own tests  waiting  usage",
             "0           5  100% 57–100             20%     1.0 h      0.0 h      0.2 h    1.0 h      -",
             "1          20  100% 84–100            100%     1.0 h      0.5 h      0.2 h    1.0 h      -"],
            "tasks: built by Bolt max, reviewed by any model, whoever planned", 25)


if __name__ == "__main__":
    unittest.main()
