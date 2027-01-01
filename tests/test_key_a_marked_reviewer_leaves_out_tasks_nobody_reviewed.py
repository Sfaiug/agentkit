"""`your runs`' team line counts no task that ran with no reviewer while a reviewer is marked,
and every such task while none is.

Black-box: history.db rows in the Home, `AK_BIN` in a person's terminal
(tests/fixtures/akterm.py), judged by the screen without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_limits_page import MODELS
from test_key_models_json_counts_tasks_by_team import history, run

REVIEWED = [run(f"fix-api-{n}", 1 + n / 100) for n in range(20)]
UNREVIEWED = [run(f"fix-docs-{n}", 2 + n / 100, reviewer=None, no_review=1, rounds_used=0,
                  reviewer_seconds=0) for n in range(5)]
REVIEWS = [(row["run_id"], 1, "medium") for row in REVIEWED]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMarkedReviewerLeavesOutTasksNobodyReviewed(unittest.TestCase):
    def check(self, reviewers, total):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        path = akconfig.write(home, MODELS, workers=["bolt"], reviewers=reviewers)
        if not reviewers:
            path.write_text(path.read_text().replace("[defaults]\n",
                                                     "[defaults]\nreviewers = []\n"))
        history(home, REVIEWED + UNREVIEWED, REVIEWS)
        term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
        term.open("Your runs")
        shown = term.wait(lambda screen: "Your team now:" in screen and "esc back" in screen)
        self.assertTrue(any(line.strip().startswith(f"Your team now: {total} of {total} tasks")
                            for line in shown.splitlines()), shown)

    def test_marked_reviewer_excludes_tasks_that_ran_with_no_reviewer(self):
        self.check(["crux"], 20)

    def test_no_marked_reviewer_counts_tasks_that_ran_with_no_reviewer(self):
        self.check([], 25)


if __name__ == "__main__":
    unittest.main()
