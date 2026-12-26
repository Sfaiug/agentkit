"""Under `rescope_findings` on `config · limits`, what your tasks took by the issues their first
review found (`ak models --json`'s `runs.first_issues`,
tests/test_key_models_json_counts_tasks_by_first_issues.py): a row per number of issues, fewest
first, none made of several -- its tasks, the share that merged, the share merged in its first
run (tests/test_key_limits_rescoping_table_first_run.py), the hours its tasks spent and what
they took in all three roles as money beside its share of one login's week on its plan (the
share alone where a plan has no price, `-` with no points), each per merged task or `in all`
with no merges, as the size table writes them
(tests/test_key_limits_size_table.py), those at or over the threshold marked
(tests/test_key_the_rescoping_table_marks_rows_at_or_over_its_threshold.py).
Fixed columns where the table fits, folded rows with named numbers where it does not.

The owner's ask of 24 Nov 2026: "at what point should a task be rewritten or split depending on
how many isues the reviewer finds".  Black-box: history.db rows in the Home, `AK_BIN` in a
person's terminal (tests/fixtures/akterm.py), judged by the screen without colour; it fails
against `/bin/false`.
"""

from contextlib import closing
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from test_key_limits_evidence_is_its_table import LIMITS
from test_key_limits_size_table import MODELS, drawn, marked, opened, unbarred, wider
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN

NAME, _, _, HEADING, *_ = LIMITS["rescope_findings"]
# (issues, tasks, tasks live): each task spends RUN's 1 h build, 0.5 h review, 0.25 h checks
# and 1 h waiting
ROWS = [(0, 20, 16), (2, 20, 10), (6, 20, 0), (8, 5, 0)]
# 0's 12 points of ChatGPT Pro ($200) over 16 tasks live: $0.35 and 12 / 16 = 0.75 -> 0.8%
TABLE = ["issues  tasks     merged               in first run  building  reviewing  own tests  waiting         usage",
         "0          20  80% 58–92  ──────━━•━─           80%     1.2 h      0.6 h      0.3 h    1.2 h  $0.35 · 0.8%",
         "2          20  50% 30–70  ───━━•━━───           50%     2.0 h      1.0 h      0.5 h    2.0 h             -",
         "6          20    0% 0–16  •━━────────            0%    20.0 h     10.0 h      5.0 h   20.0 h             -  in all",
         "8           5    0% 0–43  •━━━━──────            0%     5.0 h      2.5 h      1.2 h    5.0 h             -  in all"]
AT = "at or over"    # the mark of a row at or over the threshold


def open_at(case, limit, rows=ROWS, paid="fix-api-0-0", size=(100, 40)):
    """A Home of its own (`paid_home`) with a task per `rows` and `rescope_findings = limit`,
    opened on that row."""
    names = [(issues, f"fix-api-{issues}-{n}", n < live)
             for issues, tasks, live in rows for n in range(tasks)]
    home = paid_home(case, {"rescope_findings": limit},
                     [run(name, 1 + at / 10, **({} if live else FAILED))
                      for at, (_, name, live) in enumerate(names)],
                     [(name, 1, "medium", "FAIL", issues) for issues, name, _ in names], paid)
    return opened(case, home, NAME, size=size)


def paid_home(case, settings, runs, reviews, paid, model="bolt-3"):
    """A Home of its own holding `runs` and `reviews` (`history`), `paid` building 12 points of
    ChatGPT Pro on `model`, unless given another than its run recorded (a handover, which the
    Limits tables still count), its config.toml setting `settings`."""
    home = Home()
    case.addCleanup(home.close)
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, MODELS, settings=settings,
                   providers={"openai": {"mode": "subscription", "accounts": ["default"]}})
    history(home, runs, reviews)
    week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
        "openai": {"accounts": {"default": {"meters": [week]}}}}})
    turn = home.path / f".agentkit/runs/{paid}/round-1/executor-default"
    turn.mkdir(parents=True)
    (turn / "harness").write_text("codex")
    used = {"meter_readings": [("openai", "default", "weekly", used, THEN + DAY, 7 * DAY,
                                THEN - ago * HOUR, "probe", "pro", None)
                               for ago, used in ((50, 0), (40, 12))],
            "turn_usage": [(paid, "executor", str(turn), "default", model, THEN - 45 * HOUR,
                            100_000, 0, 0, 0)]}
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        for table, items in used.items():
            db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
    return home


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class FirstIssuesTable(unittest.TestCase):
    def test_at_120_cells_a_mark_drops_the_bars_and_raising_past_it_brings_them_back(self):
        term = open_at(self, 6, size=(120, 40))
        term.wait(drawn(marked(unbarred(TABLE), AT, 3, 4), (f"{HEADING} · last 30 days",)))
        # 6 to 9 (past every row's issues), one step at a time: a save past motion.WAIT drops
        # keys queued over it (menu._saving).
        for value in (7, 8, 9):
            term.keys("Right")
            term.wait(f"◂ {value} ▸")
        term.wait(drawn(TABLE, (f"{HEADING} · last 30 days",)))

    def test_at_120_cells_the_bars_stay_beside_a_mark_where_both_fit(self):
        # no row paid: `usage` as `-` leaves the bars room beside `at or over  in all`
        term = open_at(self, 6, rows=[(5, 10, 1), (6, 20, 0)], size=(120, 40))
        table = ["issues  tasks    merged               in first run  building  reviewing  own tests  waiting  usage",
                 "5          10  10% 2–40  ━•━━━──────           10%    10.0 h      5.0 h      2.5 h   10.0 h      -",
                 "6          20   0% 0–16  •━━────────            0%    20.0 h     10.0 h      5.0 h   20.0 h      -  in all"]
        term.wait(drawn(marked(table, AT, 2), (f"{HEADING} · last 30 days",)))

    def test_a_row_of_19_tasks_shows_its_own_numbers_and_rows_stay_apart(self):
        # 7 has 19 tasks, all live and alone paid: the usage is its own; 9 stays a row of its own
        term = open_at(self, 6, rows=[(0, 20, 16), (7, 19, 19), (9, 20, 10)], paid="fix-api-7-0",
                       size=(120, 40))
        table = ["issues  tasks       merged               in first run  building  reviewing  own tests  waiting         usage",
                 "0          20    80% 58–92  ──────━━•━─           80%     1.2 h      0.6 h      0.3 h    1.2 h             -",
                 "7          19  100% 83–100  ────────━━•          100%     1.0 h      0.5 h      0.2 h    1.0 h  $0.29 · 0.6%",
                 "9          20    50% 30–70  ───━━•━━───           50%     2.0 h      1.0 h      0.5 h    2.0 h             -"]
        term.wait(drawn(marked(unbarred(table), AT, 2, 3), (f"{HEADING} · last 30 days",)))

    def test_an_unknown_hour_hides_a_row_s_figures_but_its_first_run_share(self):
        runs = [run("fix-api-0", 1, executor_seconds=float("inf")), run("fix-api-1", 1, **FAILED)]
        home = paid_home(self, {}, runs, [(row["run_id"], 1, "medium", "FAIL", 2) for row in runs],
                         "fix-api-0")
        opened(self, home, NAME).wait(drawn(
            ["issues  tasks  merged  in first run  building  reviewing  own tests  waiting  usage",
             "2           2                   50%"], (f"{HEADING} · last 30 days",)))

    def test_with_no_task_the_heading_says_none_yet(self):
        shown = open_at(self, 6, rows=[]).wait(
            lambda screen: f"  {HEADING} · none yet" in map(str.rstrip, screen.split("\n")))
        self.assertNotIn("issues  tasks", shown)

    def test_at_40_cells_rows_fold_with_named_numbers_and_fit_the_terminal(self):
        term = open_at(self, 6, size=(40, 50))
        shown = term.wait(drawn(["0  20 tasks",
                                 "  merged 80% 58–92  in first run 80%",
                                 "  building 1.2 h  reviewing 0.6 h",
                                 "  own tests 0.3 h  waiting 1.2 h",
                                 "  usage $0.35 · 0.8%",
                                 "2  20 tasks",
                                 "  merged 50% 30–70  in first run 50%",
                                 "  building 2.0 h  reviewing 1.0 h",
                                 "  own tests 0.5 h  waiting 2.0 h",
                                 "  usage -",
                                 f"6  20 tasks  {AT}  in all",
                                 "  merged 0% 0–16  in first run 0%",
                                 "  building 20.0 h  reviewing 10.0 h",
                                 "  own tests 5.0 h  waiting 20.0 h",
                                 "  usage -",
                                 f"8  5 tasks  {AT}  in all",
                                 "  merged 0% 0–43  in first run 0%",
                                 "  building 5.0 h  reviewing 2.5 h",
                                 "  own tests 1.2 h  waiting 5.0 h",
                                 "  usage -"],
                                ["Time and usage per merged task, by",
                                 "first-review issues · last 30 days"]))
        self.assertNotIn("issues  tasks", shown)
        self.assertFalse(wider(term, 40))


if __name__ == "__main__":
    unittest.main()
