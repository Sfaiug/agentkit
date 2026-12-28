"""`ak models` prints a line on the team now, a table per role as `your runs` opens it,
and one muted line under the last table saying what their short headings count.
It asks no board and needs none held.  The line on top of `ak models`: the team now's tasks, those that merged and per merged task the
hours of work and of wait and, where every plan they took points of has a price, the total they
took per merged task in money; under it, one indented line for each role that took usage (a role
that took none left out), with a bar of its share of the largest role's money where every plan is
priced (dropped first on a narrow width) and its amount and week share; then each
role's rows in `own`'s order, those in use marked, each with its tasks, the share that merged
then the range its true rate lies in, 95% sure (the Wilson score interval, in whole percents),
its role's own numbers, work and wait (per merged task, building and reviewing in work, the task's
own checks and waiting in wait), and usage (per merged task,
what its model took of its plans in that role over all its tasks, in money and as a share
of a week — the share alone where a plan it took points of has no price, a dash where it holds
no points): an orchestrator's share of plan lines with a merged task (`plan lines`, a
dash below 20 of them), median turn time (`answers in`) and `missed asks` per done check
(each a dash below 20 turns or checks), a builder's share that passed its first review
and reviews per task, a reviewer's issues per task, how many disputes it took back out of
those decided (a dash where none were decided) and the share of tasks live that broke at
landing (a dash below 20 live).
A row of fewer than 20 tasks shows its tasks alone; one with no merge says its work, wait and
usage in all, its usage ending ` in all`.
A model is named as every screen names it at its effort, plain whatever its label holds, by the
name its runs kept once no longer configured or where its label drawn plain is empty.  All three
tables print, a history of one role's former model alone too, the names, tasks and merged
standing under each other; where a table's columns pass the edge every row folds, no column
headed: its model's line, then each number it shows after its column's name, indented, an
over-wide pair wrapping onto indented lines, no line passing the edge and no word that fits cut.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_answer.py sets it up, no
board held and the boards' proxy answering nobody, the tasks and their reviews written into the
Home's history.db as tests/test_key_models_json_counts_tasks_by_team.py writes them, what they
took as tests/test_key_models_json_run_usage.py writes it; judged by the output, the exit code
and the boards' and the matrix's files left unwritten.  Fails against /bin/false.
"""

from contextlib import closing
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_json_run_usage import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN

# The team now: nova orchestrating at high, bolt building at max, crux reviewing at medium,
# crux's label holding a terminal style, then one left open that, drawn with its effort, would
# take the effort's first letter; echo configured but in no role, its label a style alone
MODELS = {"nova": {"harness": "claude", "label": "Acme Nova 7 Plus"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "max"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "medium",
                   "label": "\x1b[1mCrux 2\x1b["},
          "echo": {"harness": "codex", "label": "\x1b[2m"}}
# (name, tasks, of them live, the team): the team now's; the same with nova's effort not
# recorded; gale, no longer configured, building; and echo reviewing.  Each task is one run of
# 2.75 hours, one of them waiting.
TEAMS = [("now", 24, 18, {}), ("unrecorded", 20, 5, {"orchestrator_effort": None}),
         ("gale", 19, 10, {"executor": "gale", "executor_effort": "high"}),
         ("echo", 30, 0, {"reviewer": "echo"})]
NOVA = "Acme Nova 7 Plus"
HEADS = {"ORCHESTRATOR": "tasks  merged  plan lines  answers in  missed asks  work  wait  usage",
         "BUILDER": "tasks  merged  passed 1st review  reviews  work  wait  usage",
         "REVIEWER": "tasks  merged  issues  taken back  broke later  work  wait  usage"}
# The team now: the first two teams, 23 of 44 live, 66 h of work and 55 h of wait
TEAM = ["Your team now: 23 of 44 tasks merged,", "2.9 h of work and 2.4 h of wait per",
        "merged task"]
# Under the last table: what the short headings count, wide, on 100 cells and on 40
TASKS = ("tasks: builders with the reviewers you use now, reviewers with the builders, "
         "orchestrators with both, at no other effort")
MERGED = "merged: % of tasks, then 95% range"
PLAN_LINES = "plan lines: of those with counted tasks, % where any task merged, even on retry"
COSTS = ["work: building and reviewing, wait: the task's own checks and waiting",
         "work, wait and usage: all rounds and attempts in a row, including failures, "
         "divided by merged tasks",
         "usage: cost and share of a login's week, an orchestrator's adds its own changes"]
TAKEN_BACK = "taken back: conceded or dropped, out of all decided disputes"
BROKE_LATER = "broke later: passed review, then failed the full test run before merging, of merged tasks"
NOTE = [TASKS, f"{MERGED} · {PLAN_LINES}", "answers in: half its turns take no longer · "
        "missed asks: what you asked for that a finished job lacked, per check",
        f"reviews and issues: per task · {TAKEN_BACK}", BROKE_LATER, *COSTS]
NOTE_100 = ["tasks: builders with the reviewers you use now, reviewers with the builders, "
            "orchestrators with", f"both, at no other effort · {MERGED}",
            PLAN_LINES, "answers in: half its turns take no longer",
            "missed asks: what you asked for that a finished job lacked, per check · "
            "reviews and issues: per task", TAKEN_BACK, BROKE_LATER, *COSTS]
NOTE_FOLDED = ["tasks: builders with the reviewers you",
               "use now, reviewers with the builders,",
               "orchestrators with both, at no other", "effort",
               MERGED,
               "plan lines: of those with counted tasks,",
               "% where any task merged, even on retry",
               "answers in: half its turns take no", "longer",
               "missed asks: what you asked for that a", "finished job lacked, per check",
               "reviews and issues: per task",
               "taken back: conceded or dropped, out of", "all decided disputes",
               "broke later: passed review, then failed",
               "the full test run before merging, of", "merged tasks",
               "work: building and reviewing, wait: the",
               "task's own checks and waiting",
               "work, wait and usage: all rounds and",
               "attempts in a row, including failures,",
               "divided by merged tasks",
               "usage: cost and share of a login's week,", "an orchestrator's adds its own changes"]
# The widest page ak draws, on which the three tables fit as columns with each row's range bar;
# `OWN` is the same tables without the bar, as on 100 cells (and `tests/test_key_your_runs_screen.py`)
WIDE = 120
REVIEWER_100 = f"REVIEWER{' ' * 17}tasks     merged  issues  taken back  broke later   work   wait  usage"
OWN = [" ".join(TEAM), "",
       f"ORCHESTRATOR{' ' * 13}tasks     merged  plan lines  answers in  missed asks   work   wait  usage",
       f"● {NOVA} high     24  75% 55–88           -           -            -  2.0 h  1.7 h      -",
       "",
       f"BUILDER{' ' * 18}tasks     merged  passed 1st review  reviews   work   wait  usage",
       f"■ Bolt 3 max{' ' * 16}44  52% 38–66                36%      2.1  2.9 h  2.4 h      -",
       "",
       f"REVIEWER{' ' * 17}tasks     merged  issues  taken back  broke later    work    wait     usage",
       f"■ Crux 2[ medium{' ' * 12}44  52% 38–66     2.2           -           0%   2.9 h   2.4 h         -",
       f"□ echo medium{' ' * 15}30    0% 0–11     4.0           -            -  45.0 h  37.5 h  - in all",
       "", *NOTE]
OWN_WIDE = [" ".join(TEAM), "",
            f"ORCHESTRATOR{' ' * 13}tasks     merged{' ' * 15}plan lines  answers in  missed asks   work   wait  usage",
            f"● {NOVA} high     24  75% 55–88  ──────━━•━─           -           -            -  2.0 h  1.7 h      -",
            "",
            f"BUILDER{' ' * 18}tasks     merged{' ' * 15}passed 1st review  reviews   work   wait  usage",
            f"■ Bolt 3 max{' ' * 16}44  52% 38–66  ────━•━━───                36%      2.1  2.9 h  2.4 h      -",
            "",
            f"REVIEWER{' ' * 17}tasks     merged{' ' * 15}issues  taken back  broke later    work    wait     usage",
            f"■ Crux 2[ medium{' ' * 12}44  52% 38–66  ────━•━━───     2.2           -           0%   2.9 h   2.4 h         -",
            f"□ echo medium{' ' * 15}30    0% 0–11  •━─────────     4.0           -            -  45.0 h  37.5 h  - in all",
            "", *NOTE]
# On 40 cells every row folds: its model's line, then each number it shows after its column's
# name, as many to a line as fit
FOLDED = [*TEAM, "", "ORCHESTRATOR", f"● {NOVA} high",
          "  tasks 24  merged 75% 55–88", "  plan lines -  answers in -",
          "  missed asks -  work 2.0 h  wait 1.7 h", "  usage -",
          "", "BUILDER", "■ Bolt 3 max",
          "  tasks 44  merged 52% 38–66", "  passed 1st review 36%  reviews 2.1",
          "  work 2.9 h  wait 2.4 h  usage -",
          "", "REVIEWER", "■ Crux 2[ medium",
          "  tasks 44  merged 52% 38–66  issues 2.2",
          "  taken back -  broke later 0%", "  work 2.9 h  wait 2.4 h  usage -",
          "□ echo medium",
          "  tasks 30  merged 0% 0–11  issues 4.0", "  taken back -  broke later -",
          "  work 45.0 h  wait 37.5 h", "  usage - in all",
          "", *NOTE_FOLDED]


def reviews(run_id, n, live):
    """Task `n`'s reviews: a live one's first passes but every fourth's; a failed first finds two
    issues, then one more round passes where the task merged, two fail one each where not."""
    if live and n % 4:
        return [(run_id, 1, "medium")]
    return [(run_id, 1, "medium", "FAIL", 2), *([(run_id, 2, "medium")] if live else [
        (run_id, 2, "medium", "FAIL", 1), (run_id, 3, "medium", "FAIL", 1)])]


def home_of(teams, reviewed=reviews, findings=None):
    """A Home of MODELS, the team now [defaults], whose history holds `teams`' tasks, each
    reviewed as `reviewed` reviews it, and `findings` (history's)."""
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"])
    runs = [run(f"fix-{name}-{n}", n / 24, **fields, **({} if n < live else FAILED))
            for name, tasks, live, fields in teams for n in range(tasks)]
    history(home, runs, [review for name, tasks, live, _ in teams for n in range(tasks)
                         for review in reviewed(f"fix-{name}-{n}", n, n < live)], findings)
    return home


def used_home(*second, merged=20):
    """A Home of MODELS whose team now's 20 tasks, `merged` of them merged, took, on plans priced
    as tests/test_key_models_json_money.py prices them and recorded as
    tests/test_key_models_json_run_usage.py records them: nova orchestrating 7 points of Max 20x
    ($200, 180 euros), bolt building 12 of ChatGPT's Pro ($200, no euro price) and 4 of its $500
    plan, crux reviewing none; or the 4 split evenly between turns of 100,000 tokens each in the
    roles `second` names, all run by the model of the last of them (crux taking over a build), as
    a login's week fits a rate only where one model ran in it."""
    home = home_of([("now", 20, merged, {})])
    logins = {"anthropic": ["default"], "openai": ["default", "second"]}
    week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": NOW + DAY}
    home.write(".agentkit/state/usage.json", {"fetched_at": NOW, "providers": {
        provider: {"accounts": {account: {"meters": [week]} for account in accounts}}
        for provider, accounts in logins.items()}})
    rows = {"meter_readings": [
        (provider, account, "weekly", used, THEN + DAY, 7 * DAY, THEN - ago * HOUR, "probe",
         plan, None)
        for provider, account, plan, rose in (("anthropic", "default", "max 20x", 7),
                                              ("openai", "default", "pro", 12),
                                              ("openai", "second", "promax", 4))
        for ago, used in ((50, 0), (40, rose))],
        "seat_usage": [("claude:event-0", THEN - 45 * HOUR, 100_000, "default", "nova", "nova",
                        "high")],
        "turn_usage": []}
    second = second or ["executor"]
    ran = {"executor": "bolt-3", "reviewer": "crux-2"}
    turns = [("default", "executor", "bolt-3"),
             *(("second", role, ran[second[-1]]) for role in second)]
    for n, (account, role, model) in enumerate(turns):
        turn = home.path / f".agentkit/runs/fix-now-0/round-1/{role}-{n}"
        turn.mkdir(parents=True)
        (turn / "harness").write_text("codex")
        rows["turn_usage"].append(("fix-now-0", role, str(turn), account, model,
                                   THEN - 45 * HOUR, 100_000, 0, 0, 0))
    with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
        for table, items in rows.items():
            db.execute(f"CREATE TABLE {table} ({TABLES[table]})")
            db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(items[0]))})", items)
    return home


# used_home's team now, before what it took
USED_TEAM = ("Your team now: 20 of 20 tasks merged, "
             "1.5 h of work and 1.2 h of wait per merged task")


class ModelsOwnTables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home, cls.used = home_of(TEAMS), used_home()
        cls.addClassCleanup(cls.home.close)
        cls.addClassCleanup(cls.used.close)

    def own(self, columns, home=None):
        """What `ak models` prints on `columns` cells, every line as wide as the terminal at most
        and none holding a terminal style."""
        done = (home or self.home).ak("models", env={**ENV, "COLUMNS": str(columns)})
        self.assertEqual(done.code, 0, done.err)
        shown = done.out.splitlines()
        self.assertEqual([line for line in shown if len(line) > columns], [], columns)
        self.assertNotIn("\x1b", done.out)
        return shown

    def priced(self, currency="USD", columns=WIDE, home=None):
        """`own` of `home` (`self.used`) on `columns` cells, its plans priced in `currency`."""
        home = home or self.used
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"],
                       reviewers=["crux"], settings={"money": {"currency": currency}},
                       providers={"anthropic": {"mode": "subscription", "accounts": ["default"]},
                                  "openai": {"mode": "subscription",
                                             "accounts": ["default", "second"]}})
        return self.own(columns, home)

    def took(self, currency="USD"):
        """Each row in use's usage per merged task in `self.used`, wide, in `currency`, by its
        model's name's first word."""
        return {line.split()[1]: line.split("1.2 h")[1].strip()
                for line in self.priced(currency) if line.startswith(("●", "■"))}

    def test_on_a_wide_page_each_role_s_rows_stand_under_their_headings(self):
        shown = self.own(WIDE)
        self.assertEqual(shown, OWN_WIDE)
        self.assertEqual(self.own(100), [*OWN[:-len(NOTE)], *NOTE_100])
        # each table's own columns after the name, tasks and merged, which stand under each
        # other in all three
        self.assertEqual({line.index("merged") for line in shown
                          if line.startswith(tuple(HEADS))}, {35})

    def test_it_asks_no_board(self):
        self.own(WIDE)
        state = self.home.path / ".agentkit/state"
        self.assertEqual([name for name in ("boards.json", "matrix.json")
                          if (state / name).exists()], [])

    def test_on_40_cells_each_number_follows_its_model_s_line_with_its_name(self):
        self.assertEqual(self.own(40), FOLDED)
        # narrower, a name too wide wraps at its words, and a line's indent gives way before
        # its number is parted from its name
        shown = self.own(22)
        at = shown.index("ORCHESTRATOR")
        self.assertEqual(shown[at:at + 4], ["ORCHESTRATOR", "● Acme Nova 7 Plus", "  high",
                                            "  tasks 24"])
        at = shown.index("BUILDER")
        self.assertEqual(shown[at:at + 5], ["BUILDER", "■ Bolt 3 max", "  tasks 44",
                                            "  merged 52% 38–66", " passed 1st review 36%"])

    def test_an_over_wide_folded_pair_s_second_line_starts_under_its_first(self):
        shown = self.own(20)
        at = shown.index("BUILDER")
        self.assertEqual(shown[at:at + 10], [
            "BUILDER", "■ Bolt 3 max", "  tasks 44", "  merged 52% 38–66",
            "  passed 1st review", "  36%", "  reviews 2.1", "  work 2.9 h", "  wait 2.4 h",
            "  usage -"])
        # a number wider than the screen is cut, its lines kept under its row's: 2**200 h of
        # building and RUN's half hour of review, summed exactly
        with home_of([("now", 20, 20, {"executor_seconds": 2.0 ** 200 * 3600})]) as home:
            shown = self.own(40, home)
        at, hours = shown.index("  work"), f"{2 ** 200}.5"
        self.assertEqual(shown[at:at + 4], ["  work", f"  {hours[:38]}", f"  {hours[38:]} h",
                                            "  wait 1.2 h  usage -"])

    def test_hours_a_sum_overflowed_are_unknown_and_below_zero_keep_their_minus(self):
        # a REAL column a sum overflowed holds no number of hours, so neither does any sum of it,
        # however large its exact parts; -1.6 h of building beside RUN's half hour of review
        # leaves -1.1 h
        for fields, said in (
                ({"executor_seconds": float("inf")}, "- of work and 1.2 h"),
                ({"slot_wait_seconds": 1e308, "suite_wait_seconds": 1e308,
                  "merge_wait_seconds": float("inf")}, "1.5 h of work and -"),
                ({"executor_seconds": -5760}, "-1.1 h of work and 1.2 h")):
            with home_of([("now", 20, 20, fields)]) as home:
                shown = self.own(WIDE, home)
            self.assertEqual(shown[0], f"Your team now: 20 of 20 tasks merged, {said} of wait "
                                       "per merged task")

    def test_taken_back_counts_conceded_and_dropped_out_of_decided_disputes(self):
        # crux's 20 tasks each fail once on 2 issues, of the 40 one conceded, one dropped and
        # one upheld; echo's 20 pass at once on none
        def reviewed(run_id, n, live):
            return ([(run_id, 1, "medium", "FAIL", 2), (run_id, 2, "medium")]
                    if run_id.startswith("fix-now") else [(run_id, 1, "medium")])
        findings = [("fix-now-0", "conceded"), ("fix-now-1", "dropped"), ("fix-now-2", "upheld")]
        with home_of([("now", 20, 20, {}), ("echo", 20, 20, {"reviewer": "echo"})], reviewed,
                     findings) as home:
            shown = self.own(WIDE, home)
        # `merged` heads its wider cells, with each row's range bar beside it
        head = f"REVIEWER{' ' * 17}tasks       merged{' ' * 15}issues  taken back  broke later   work   wait  usage"
        self.assertEqual(shown[shown.index(head):], [
            head,
            f"■ Crux 2[ medium{' ' * 12}20  100% 84–100  ────────━━•     2.0         2/3           0%  1.5 h  1.2 h      -",
            f"□ echo medium{' ' * 15}20  100% 84–100  ────────━━•     0.0           -           0%  1.5 h  1.2 h      -",
            "", *NOTE])

    def test_a_history_of_a_former_builder_alone_prints_all_three_tables(self):
        with home_of(TEAMS[2:3]) as home:
            self.assertEqual(self.own(WIDE, home), [
                "Your team now has no task yet", "",
                f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
                f"BUILDER{' ' * 18}{HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}0", "",
                f"REVIEWER{' ' * 17}{HEADS['REVIEWER']}", f"■ Crux 2[ medium{' ' * 13}0",
                "", *NOTE])

    def test_no_marked_reviewer_counts_tasks_with_and_without_review(self):
        with home_of([("alone", 1, 1, {"reviewer": None, "rounds_used": 0, "reviewer_seconds": 0}),
                      ("reviewed", 1, 1, {})],
                     lambda run_id, *_: [] if run_id.startswith("fix-alone-") else
                     [(run_id, 1, "medium")]) as home:
            self.assertEqual(self.own(WIDE, home)[0], "Your team now: 1 task")
            path = akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"])
            # the fixture leaves an empty list out, which reads as reviewers = workers
            path.write_text(path.read_text().replace("[defaults]\n",
                                                     "[defaults]\nreviewers = []\n"))
            shown = self.own(WIDE, home)
        self.assertEqual(shown[:7], [
            "Your team now: 2 tasks", "",
            f"ORCHESTRATOR{' ' * 13}{HEADS['ORCHESTRATOR']}", f"● {NOVA} high      2", "",
            f"BUILDER{' ' * 18}{HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}2"])

    def test_a_builder_s_two_priced_plans_read_their_money_and_shares_summed(self):
        # bolt: (12 points * $200 + 4 * $500) / 20 tasks / 100 * 12 / 52, and 16 / 20 points;
        # nova's 7 / 20 points exactly 0.35, which no float holds
        self.assertEqual(self.took(), {"Acme": "$0.16 · 0.4%",
                                       "Bolt": "$0.51 · 0.8%", "Crux": "-"})

    def test_a_plan_with_no_price_leaves_the_share_alone(self):
        self.assertEqual(self.took("EUR")["Bolt"], "0.8%")

    def test_euros_read_with_the_euro_sign(self):
        self.assertEqual(self.took("EUR")["Acme"], "€0.15 · 0.4%")

    def test_the_team_s_line_says_what_a_merged_task_took_in_all_and_by_role(self):
        # crux reviewing 3 of the $500 plan's 4 points: 3 * $500 / 20 tasks / 100 * 12 / 52 to
        # the cent; the sum is the cents shown, though all of it, $0.669..., would read $0.67
        with used_home("executor", *["reviewer"] * 3) as home:
            self.assertEqual(self.priced(home=home)[:4], [
                f"{USED_TEAM}, $0.66 per merged task",
                "  orchestrating  ━━━━━╸─────  $0.16 · 0.4%",
                "  building       ━━━━━━━━━━━  $0.33 · 0.6%",
                "  reviewing      ━━━━━╸─────  $0.17 · 0.2%"])
            # on 40 cells the bars drop first and the team line breaks between its clauses
            self.assertEqual(self.priced(columns=40, home=home)[:6], [
                "Your team now: 20 of 20 tasks merged,",
                "1.5 h of work and 1.2 h of wait per",
                "merged task, $0.66 per merged task",
                "  orchestrating  $0.16 · 0.4%",
                "  building       $0.33 · 0.6%",
                "  reviewing      $0.17 · 0.2%"])

    def test_a_role_that_took_no_points_is_left_out_of_the_team_s_line(self):
        self.assertEqual(self.priced()[:4], [
            f"{USED_TEAM}, $0.67 per merged task",
            "  orchestrating  ━━━╸───────  $0.16 · 0.4%",
            "  building       ━━━━━━━━━━━  $0.51 · 0.8%",
            ""])

    def test_a_plan_with_no_price_leaves_the_team_s_line_its_hours(self):
        self.assertEqual(self.priced("EUR")[:4], [
            USED_TEAM,
            "  orchestrating  €0.15 · 0.4%",
            "  building       0.8%",
            ""])

if __name__ == "__main__":
    unittest.main()
