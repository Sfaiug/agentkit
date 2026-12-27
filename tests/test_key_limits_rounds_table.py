"""Under `review_rounds` on `config · limits`, what your tasks took by the review rounds they went
through (`ak models --json`'s `runs.rounds`, tests/test_key_models_json_counts_tasks_by_rounds.py):
a row per number of rounds, fewest first, its cells written as the table under
`rescope_findings` writes its own (tests/test_key_limits_first_issues_table.py), `merged` with
its likely range and, where it fits, its bar (tests/test_key_limits_went_live_range.py), its `usage`
money beside its share of one login's week on its plan (the share alone where a plan has no
price, `-` with no points). Rows above the limit read `over` as ← and → change it, unless off.
Their tasks went through a relaunch or an extra round, as a task a real run merged in its fourth
round (tests/test_key_one_finding_left_gets_extra_rounds.py) does. Fixed columns where the
table fits, folded rows with named numbers where it does not.

The owner's ask of 24 Nov 2026: "a real way to visualize this data, work with it and from it be
abel to make the best decision".  Black-box: history.db rows in the Home, `AK_BIN` in a
person's terminal (tests/fixtures/akterm.py), judged by the screen without colour; it fails
against `/bin/false`.
"""

import json
import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import REAL_TMUX, Home
from fixtures.fakegh import GitHub
from fixtures.gitrig import Rig
from test_key_limits_evidence_is_its_table import LIMITS
from test_key_limits_first_issues_table import paid_home
from test_key_limits_size_table import drawn, marked, opened, unbarred, wider
from test_key_models_json_counts_tasks_by_team import FAILED, run
from test_key_one_finding_left_gets_extra_rounds import DISPUTE, FIX, ONE, WORK

TITLE = LIMITS["review_rounds"][3]
HEADING = (f"{TITLE} · last 30 days",)
# (rounds, tasks, tasks live): each task spends RUN's 1 h build, 0.5 h review, 0.25 h checks and
# 1 h waiting, a review in each of its rounds
ROWS = [(1, 20, 16), (2, 20, 10), (3, 20, 0), (4, 20, 5), (5, 5, 0)]
# 1's 12 points of ChatGPT Pro ($200) over 16 tasks live: $0.35 and 12 / 16 = 0.75 -> 0.8%
TABLE = ["rounds  tasks     merged               merged by then  building  reviewing  own tests  waiting         usage",
         "1          20  80% 58–92  ──────━━•━─             19%     1.2 h      0.6 h      0.3 h    1.2 h  $0.35 · 0.8%",
         "2          20  50% 30–70  ───━━•━━───             31%     2.0 h      1.0 h      0.5 h    2.0 h             -",
         "3          20    0% 0–16  •━━────────             31%    20.0 h     10.0 h      5.0 h   20.0 h             -  in all",
         "4          20  25% 11–47  ─━•━━━─────             36%     4.0 h      2.0 h      1.0 h    4.0 h             -",
         "5           5    0% 0–43  •━━━━──────             36%     5.0 h      2.5 h      1.2 h    5.0 h             -  in all"]


def over(table, *rows):
    return marked(table, "over", *rows)


def open_at(case, limit, rows=ROWS, size=(120, 40)):
    """A Home of its own with a task per `rows`, round 1's first building 12 points of ChatGPT
    Pro, and `review_rounds = limit`, opened on that row."""
    names = [(rounds, f"fix-api-{rounds}-{n}", n < live)
             for rounds, tasks, live in rows for n in range(tasks)]
    settings = {"review_rounds": limit}
    home = paid_home(case, settings,
                     [run(name, 1 + at / 10, rounds_used=rounds, policy=json.dumps(settings),
                          **({} if live else FAILED))
                      for at, (rounds, name, live) in enumerate(names)],
                     [(name, at, "medium") for rounds, name, _ in names
                      for at in range(1, rounds + 1)], "fix-api-1-0")
    return opened(case, home, "Review rounds", size=size)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RoundsTable(unittest.TestCase):
    def test_at_120_cells_each_number_of_rounds_shows_its_numbers_without_bars(self):
        open_at(self, 3).wait(drawn(over(unbarred(TABLE), 4, 5), HEADING))

    def test_left_moves_over_onto_the_row_it_now_passes_and_off_keeps_in_all(self):
        term = open_at(self, 3, size=(118, 40))
        term.wait(drawn(over(unbarred(TABLE), 4, 5), HEADING))
        for arrows, table in ((["Left"], over(unbarred(TABLE), 3, 4, 5)),
                              (["Right"], over(unbarred(TABLE), 4, 5)),
                              (["Left"] * 3, TABLE)):
            term.keys(*arrows)
            term.wait(drawn(table, HEADING))

    def test_with_no_task_the_heading_says_none_yet(self):
        shown = open_at(self, 3, rows=[]).wait(
            lambda screen: f"  {TITLE} · none yet" in map(str.rstrip, screen.split("\n")))
        self.assertNotIn("rounds  tasks", shown)

    def test_at_40_cells_rows_fold_with_named_numbers_and_fit_the_terminal(self):
        term = open_at(self, 3, size=(40, 50))
        shown = term.wait(drawn(["1  20 tasks",
                                 "  merged 80% 58–92  merged by then 19%",
                                 "  building 1.2 h  reviewing 0.6 h",
                                 "  own tests 0.3 h  waiting 1.2 h",
                                 "  usage $0.35 · 0.8%",
                                 "2  20 tasks",
                                 "  merged 50% 30–70  merged by then 31%",
                                 "  building 2.0 h  reviewing 1.0 h",
                                 "  own tests 0.5 h  waiting 2.0 h",
                                 "  usage -",
                                 "3  20 tasks  in all",
                                 "  merged 0% 0–16  merged by then 31%",
                                 "  building 20.0 h  reviewing 10.0 h",
                                 "  own tests 5.0 h  waiting 20.0 h",
                                 "  usage -",
                                 "4  20 tasks  over",
                                 "  merged 25% 11–47  merged by then 36%",
                                 "  building 4.0 h  reviewing 2.0 h",
                                 "  own tests 1.0 h  waiting 4.0 h",
                                 "  usage -",
                                 "5  5 tasks  over  in all",
                                 "  merged 0% 0–43  merged by then 36%",
                                 "  building 5.0 h  reviewing 2.5 h",
                                 "  own tests 1.2 h  waiting 5.0 h",
                                 "  usage -"],
                                ["Time and usage per merged task, by",
                                 "review rounds · last 30 days"]))
        self.assertNotIn("rounds  tasks", shown)
        self.assertFalse(wider(term, 40))

    def test_twenty_tasks_with_none_live_show_their_total(self):
        term = open_at(self, 3, rows=[(1, 20, 0)], size=(117, 40))
        shown = term.wait("←→ value")
        self.assertIn("1 20 0% 0–16 •━━──────── 0% 20.0 h 10.0 h 5.0 h 20.0 h $5.54 · 12.0% in all",
                      [" ".join(line.split()) for line in shown.splitlines()])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARunThatMergedInItsFourthRound(unittest.TestCase):
    """Three reviews each left one finding, and the fourth passed: the change merged."""

    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        rig = Rig(cls.home, "widgets")
        GitHub(cls.home).grant(rig.slug, "WRITE")       # a run that passed could push and merge
        akconfig.write(cls.home, ["opus", "astra"], workers=["opus"], reviewers=["astra"])
        fakeadapter.install(cls.home, claude=[WORK, DISPUTE, DISPUTE, FIX],
                            codex=[ONE, ONE, ONE, "pass"])
        task = taskfile.write(cls.home, rig.path, "Add retry file")
        # The Home's notify sink marks every run a test suite's, which ak never records.
        cls.done = cls.home.ak("run", str(task), env={"AK_NOTIFY_SINK": None}, timeout=600)

    def test_its_task_shows_over_the_rounds_held(self):
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        opened(self, self.home, "Review rounds", size=(115, 40)).wait(
            lambda screen: re.search(r"rounds tasks merged merged by then building reviewing own tests waiting usage "
                                     r"4 1 100% 21–100 ──━━━━━━━━• 100% (\S+ h ){4}- over",
                                     " ".join(screen.split())))


if __name__ == "__main__":
    unittest.main()
