"""Under `Rescoping threshold` on `config · limits`, the table of tasks by first-review issues
(tests/test_key_limits_first_issues_table.py) gives, after `merged` and its bar, the share of a
row's tasks whose first run merged: `merged` also counts a task relaunched from its kept
branch, and the threshold decides whether a run goes on.  The other task tables keep their
columns.

The owner's ask of 24 Nov 2026: "to be able to say at what point should a task be rewritten or
split depending on how many isues the reviewer finds".  Black-box, its page opened as
tests/test_key_limits_size_table.py opens it; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_limits_evidence_is_its_table import LIMITS, MODELS
from test_key_limits_size_table import drawn, opened
from test_key_models_json_counts_tasks_by_team import FAILED, history, run

# Ten tasks of two first-review issues: four merged in their first run, two failed and merged
# relaunched, four failed; fix-api-0 went a round past its limit, so every task table has a row.
# Twelve runs of 1 h building each over six merged tasks: 2.0 h.
NAMES = [f"fix-api-{n}" for n in range(10)]
RUNS = [*(run(name, 1, first_review_lines=40, **({} if n < 4 else FAILED))
          for n, name in enumerate(NAMES)),
        *(run(f"{name}-again", 0.5, change=name) for name in NAMES[4:6])]
RUNS[0]["policy"] = '{"review_rounds": 1}'
REVIEWS = [*((name, 1, "medium", "FAIL", 2) for name in NAMES), (NAMES[0], 2, "medium")]
TABLE = ["issues  tasks     merged               in first run  building  reviewing  own tests  waiting  usage",
         "2          10  60% 31–83  ───━━━•━━──           40%     2.0 h      1.0 h      0.5 h    2.0 h      -"]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RescopingTableFirstRun(unittest.TestCase):
    def test_only_the_rescoping_table_says_how_many_merged_in_their_first_run(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS)
        history(home, RUNS, REVIEWS)
        term = opened(self, home, LIMITS["review_rounds"][0], size=(120, 40))
        for key, steps in (("review_rounds", 0), ("executor_lines", 1), ("extra_rounds", 2)):
            term.keys(*["j"] * steps)
            name, _, _, heading, *_ = LIMITS[key]
            shown = term.wait(lambda screen: f"› {name}" in screen
                              and f"  {heading} · last 30 days\n" in screen
                              and any(line.rstrip().endswith("  usage")
                                      for line in screen.split("\n")))
            self.assertNotIn("in first run", shown)
        term.keys("j")
        term.wait(drawn(TABLE, (f"{LIMITS['rescope_findings'][3]} · last 30 days",)))


if __name__ == "__main__":
    unittest.main()
