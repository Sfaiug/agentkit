"""Under `orchestrator_lines`, the Limits table groups own changes by size in 25-line steps
(`ak models --json`'s `runs.own_sizes`, tests/test_key_models_json_counts_own_changes_by_size.py).
It reads like the task table (tests/test_key_limits_size_table.py), with `fixing` for the
builder's hours. Each row shows the merge rate, with hours and usage per 100 lines in merged
changes or `in all` with no merges. A row wholly above the limit reads `over`.

The owner's ask of 24 Nov 2026: "this hides the cost of own tests and time".  Black-box:
history.db rows in the Home, `AK_BIN` in a person's terminal (tests/fixtures/akterm.py), judged
by the screen without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_first_issues_table import paid_home
from test_key_limits_size_table import drawn, opened, wider
from test_key_models_json_counts_tasks_by_team import FAILED, run

HEADING = ("Time and usage per 100 lines in your own merged changes · last 30 days",)
# (first review's lines, changes, changes live): each change one run of RUN's 1 h build, 0.5 h
# review, 0.25 h checks and 1 h waiting
ROWS = [(25, 20, 16), (50, 20, 10), (75, 20, 0)]
# 1–25's over 400 lines live: 20 h fixing, 10 h review, 5 h checks (1.25 h, round half to even),
# 20 h waiting, and pr-25-0's 12 points of ChatGPT Pro ($200): $1.38 and 12 / 4 = 3.0%
TABLE = ["lines  changes     merged  fixing  reviewing  own tests  waiting         usage",
         "1–25        20  80% 58–92   5.0 h      2.5 h      1.2 h    5.0 h  $1.38 · 3.0%",
         "26–50       20  50% 30–70   4.0 h      2.0 h      1.0 h    4.0 h             -",
         "51–75       20    0% 0–16  20.0 h     10.0 h      5.0 h   20.0 h             -  over  in all"]


def open_at(case, rows=ROWS, paid="pr-25-0", size=(100, 40)):
    """A Home of its own (`paid_home`) with an own change per `rows`, `paid` fixing 12 points of
    ChatGPT Pro, and `orchestrator_lines = 50`, opened on that row."""
    names = [(lines, f"pr-{lines}-{n}", n < live)
             for lines, changes, live in rows for n in range(changes)]
    home = paid_home(case, {"orchestrator_lines": 50},
                     [run(name, 1 + at / 10, kind="seat PR", change=f"acme/api#{at}",
                          first_review_lines=lines, **({} if live else FAILED))
                      for at, (lines, name, live) in enumerate(names)], [], paid)
    return opened(case, home, "Max lines per orchestrator task", size=size)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class OwnSizeTable(unittest.TestCase):
    def test_at_100_cells_each_size_shows_its_numbers_and_over_above_the_limit(self):
        open_at(self).wait(drawn(TABLE, HEADING))

    def test_a_row_of_19_changes_shows_its_own_numbers(self):
        # 26–50 has 19 changes, all live and alone paid: the usage is its own
        open_at(self, rows=[(25, 20, 16), (50, 19, 19)], paid="pr-50-0").wait(drawn(
            ["lines  changes       merged               fixing  reviewing  own tests  waiting         usage",
             "1–25        20    80% 58–92  ──────━━•━─   5.0 h      2.5 h      1.2 h    5.0 h             -",
             "26–50       19  100% 83–100  ────────━━•   2.0 h      1.0 h      0.5 h    2.0 h  $0.58 · 1.3%"],
            HEADING))

    def test_at_40_cells_rows_fold_with_named_numbers_and_fit_the_terminal(self):
        term = open_at(self, size=(40, 50))
        shown = term.wait(drawn(["1–25  20 changes",
                                 "  merged 80% 58–92  fixing 5.0 h",
                                 "  reviewing 2.5 h  own tests 1.2 h",
                                 "  waiting 5.0 h  usage $1.38 · 3.0%",
                                 "26–50  20 changes",
                                 "  merged 50% 30–70  fixing 4.0 h",
                                 "  reviewing 2.0 h  own tests 1.0 h",
                                 "  waiting 4.0 h  usage -",
                                 "51–75  20 changes  over  in all",
                                 "  merged 0% 0–16  fixing 20.0 h",
                                 "  reviewing 10.0 h  own tests 5.0 h",
                                 "  waiting 20.0 h  usage -"],
                                ["Time and usage per 100 lines in your",
                                 "own merged changes · last 30 days"]))
        self.assertNotIn("lines  changes", shown)
        self.assertFalse(wider(term, 40))


if __name__ == "__main__":
    unittest.main()
