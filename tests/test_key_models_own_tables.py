"""`ak models` prints a line on the team now and a table per role as `your runs` opens it.
It asks no board and needs none held.  On top, in two lines, what the team now merged and what a
merged task took, in all and by role; then each role's rows, those in use marked: tasks, a bar and
the share merged, the role's own numbers, a dash where too few, and the time and price of that
role alone a merged task, ` in all` where none merged.  A model of under 20 is only named.
A model is named as every screen names it at its effort, plain whatever its label holds, by the
name its runs kept once no longer configured or where its label drawn plain is empty.  All three
tables print, a history of one role's former model alone too, what they share at one place;
narrower, a role's own columns go from the left, then the bars, tasks and time, each row one line.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_answer.py sets it up, no
board held and the boards' proxy answering nobody, the tasks and their reviews written into the
Home's history.db as tests/test_key_models_json_counts_tasks_by_team.py writes them, what they
took as tests/test_key_models_json_run_usage.py writes it; judged by the output, the exit code
and the boards' and the matrix's files left unwritten.  Fails against /bin/false.
"""

from contextlib import closing
import re
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import FAILED, history, run
from test_key_models_json_counts_turns_and_done_checks import TABLES
from test_key_models_json_week_meters import DAY, HOUR, NOW, THEN

# The team now: nova orchestrating at high, bolt building at max, crux reviewing at medium,
# crux's label holding a terminal style, then one left open that, drawn with its effort, would
# take the effort's first letter; echo configured but in no role, its label a style alone
MODELS = {"nova": {"harness": "claude", "label": "Acme Nova 7 Plus"},
          "bolt": {"harness": "codex", "model": "bolt-3", "effort": "max"},
          "crux": {"harness": "codex", "model": "crux-2", "effort": "medium",
                   "label": "\x1b[1mCrux 2\x1b["},
          "echo": {"harness": "codex", "label": "\x1b[2m"}}
# ... and gale, kept too, by the model id its runs recorded, its label as echo's
KEPT = {**MODELS, "gale": {"harness": "codex", "model": "gale", "label": "\x1b[2m"}}
# (name, tasks, of them live, the team): the team now's; the same with nova's effort not
# recorded; gale building; and echo reviewing.  Each task is one run of
# 2.75 hours, one of them waiting.
TEAMS = [("now", 24, 18, {}), ("unrecorded", 20, 5, {"orchestrator_effort": None}),
         ("gale", 19, 10, {"executor": "gale", "executor_effort": "high"}),
         ("echo", 30, 0, {"reviewer": "echo"})]
NOVA = "Acme Nova 7 Plus"
WIDE = 120
OWN = """\
  Your team   44 tasks    52% merged    2.9 h of work a merged task

  orchestrates                tasks  merged                    missed asks                       time                $
  ● Acme Nova 7 Plus high        24  ━━━━━━━╸──  75%                     –                          –                –

  builds                      tasks  merged              passed 1st review      reviews          time                $
  ■ Bolt 3           max         44  ━━━━━─────  52%                   36%          2.1         1.9 h                –

  reviews                     tasks  merged           issues  false alarms  broke later          time                $
  ■ Crux 2[          medium      44  ━━━━━─────  52%     2.2             –           0%         1.0 h                –
  □ echo             medium      30  ──────────   0%     4.0             –            –        15.0 h         – in all
""".splitlines()
HEADS = [line for line in OWN if line.endswith("$")]
AT_40 = """\
  Your team   44 tasks    52% merged
  2.9 h of work a merged task

  orchestrates          merged         $
  ● Acme Nova 7… high      75%         –

  builds                merged         $
  ■ Bolt 3      max        52%         –

  reviews               merged         $
  ■ Crux 2[     medium     52%         –
  □ echo        medium      0%  – in all
""".splitlines()


def reviews(run_id, n, live):
    """Task `n`'s reviews: a live one's first passes but every fourth's; a failed first finds two
    issues, then one more round passes where the task merged, two fail one each where not."""
    if live and n % 4:
        return [(run_id, 1, "medium")]
    return [(run_id, 1, "medium", "FAIL", 2), *([(run_id, 2, "medium")] if live else [
        (run_id, 2, "medium", "FAIL", 1), (run_id, 3, "medium", "FAIL", 1)])]


def home_of(teams, reviewed=reviews, findings=None, kept=None):
    """A Home of KEPT and `kept`, its entries by name too, the team now [defaults], whose history
    holds `teams`' tasks, each reviewed as `reviewed` reviews it, and `findings` (history's)."""
    home = Home()
    fakeadapter.install(home, claude="pass", codex="pass")
    akconfig.write(home, {**KEPT, **MODELS, **(kept or {})},
                   orchestrator="nova", workers=["bolt"], reviewers=["crux"])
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
    a login's week fits a rate only where one model ran in it.  Nova's 20 turns took 24
    minutes each, one from before the window a day."""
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
        "turn_usage": [],
        "seat_turns": [(f"claude:{n}", "acme", THEN - ago * DAY, seconds, "default", "nova", "high")
                       for n, (ago, seconds) in enumerate([(0, 1440)] * 20 + [(40, 86400)])]}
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


# used_home's team now, before what it cost
USED_TEAM = "  Your team   20 tasks    100% merged    1.9 h of work and"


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
        """Each row in use's time and price per merged task in `self.used`, wide, in `currency`, by
        its model's name's first word."""
        return {line.split()[1]: "  ".join(re.split(" {2,}", line)[-2:])
                for line in self.priced(currency) if line.startswith(("  ●", "  ■"))}

    def test_the_tables_stand_under_each_other_wide_and_on_a_phone(self):
        self.assertEqual((self.own(WIDE), self.own(40)), (OWN, AT_40))
        self.own(22)        # nothing passes the edge, nor do 2**200 h of building
        with home_of([("now", 20, 20, {"executor_seconds": 2.0 ** 200 * 3600})]) as home:
            for columns in (40, WIDE):
                self.own(columns, home)
        with used_home(merged=0) as home:       # a price in all cuts the names, never leaves
            shown = self.priced(columns=40, home=home)
        self.assertIn("  ● Acme…  high        0%   $3.23 in all", shown)
        self.assertIn("  ■ Bolt 3 max         0%  $10.15 in all", shown)
        # a name that fits beside its own effort is whole, whatever the longest effort is, and
        # one without an effort leaves no blank for it
        long = {"executor_effort": "persistent"}
        with home_of([("new", 24, 18, long), ("prior", 20, 0, {**long, "orchestrator": "prior"}),
                      ("bare", 20, 0, {"orchestrator": "prior", "executor": "bare",
                                       "executor_effort": "none"})],
                     kept={"nova": {**MODELS["nova"], "label": "Nova 5.6"},
                           "prior": {**MODELS["nova"], "label": "Nova 5.5"},
                           "bare": {**MODELS["bolt"], "label": "Acme Nova Plus 5.5",
                                    "model": "bare", "effort": "none"},
                           "bolt": {**MODELS["bolt"], "effort": "persistent"}}) as home:
            shown = self.own(40, home)
        self.assertIn("  ● Nova 5.6 high          75%         –", shown)
        self.assertIn("  ○ Nova 5.5 high           0%  – in all", shown)
        self.assertIn("  □ Acme Nova Plus 5.5      0%  – in all", shown)

    def test_it_asks_no_board(self):
        self.own(WIDE)
        state = self.home.path / ".agentkit/state"
        self.assertEqual([name for name in ("boards.json", "matrix.json")
                          if (state / name).exists()], [])

    def test_hours_a_sum_overflowed_are_unknown_and_below_zero_keep_their_minus(self):
        # a REAL column a sum overflowed holds no number of hours, so neither does any sum of it,
        # and the line leaves it out; -1.6 h of building beside RUN's half hour of review
        # leaves -1.1 h
        for fields, said in (
                ({"executor_seconds": float("inf")}, ""),
                ({"executor_seconds": -5760}, "    -1.1 h of work a merged task")):
            with home_of([("now", 20, 20, fields)]) as home:
                shown = self.own(WIDE, home)
            self.assertEqual(shown[0], f"  Your team   20 tasks    100% merged{said}")

    def test_false_alarms_count_conceded_and_dropped_out_of_all_findings(self):
        # crux's 20 tasks each fail once on 2 issues, of its 20 findings one conceded, one dropped
        # and one upheld; echo's 20 pass at once on none
        def reviewed(run_id, n, live):
            return ([(run_id, 1, "medium", "FAIL", 2), (run_id, 2, "medium")]
                    if run_id.startswith("fix-now") else [(run_id, 1, "medium")])
        findings = [("fix-now-0", "conceded"), ("fix-now-1", "dropped"), ("fix-now-2", "upheld")]
        findings += [(f"fix-now-{n}", None) for n in range(20)]
        with home_of([("now", 20, 20, {}), ("echo", 20, 20, {"reviewer": "echo"})], reviewed,
                     findings) as home:
            shown = self.own(WIDE, home)
        self.assertEqual([" ".join(line.split()) for line in shown[-3:]], [
            "reviews tasks merged issues false alarms broke later time $",
            "■ Crux 2[ medium 20 ━━━━━━━━━━ 100% 2.0 10% 0% 0.5 h –",
            "□ echo medium 20 ━━━━━━━━━━ 100% 0.0 – 0% 0.5 h –"])

    def test_a_history_of_a_former_builder_alone_prints_all_three_tables(self):
        with home_of(TEAMS[2:3]) as home:
            akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"])
            shown = self.own(WIDE, home)
        self.assertEqual([" ".join(line.split()) for line in shown if line][::2],
                         ["Your team no tasks yet", *(f"under 20 tasks {o}" for o in (f"{NOVA} high", "Bolt 3 max", "Crux 2[ medium"))])

    def test_no_marked_reviewer_counts_tasks_with_and_without_review(self):
        alone = {"reviewer": None, "rounds_used": 0, "reviewer_seconds": 0}
        with home_of([("alone", 19, 19, alone), ("reviewed", 1, 1, {})],
                     lambda run_id, *_: [] if run_id.startswith("fix-alone-") else
                     [(run_id, 1, "medium")]) as home:
            self.assertEqual(self.own(WIDE, home)[0], "  Your team   1 task")
            path = akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"])
            # the fixture leaves an empty list out, which reads as reviewers = workers
            path.write_text(path.read_text().replace("[defaults]\n",
                                                     "[defaults]\nreviewers = []\n"))
            shown = self.own(WIDE, home)
        self.assertEqual([re.split("(?<= 20) ", " ".join(l.split()))[0] for l in shown if l][:6:2], ["Your team 20", f"● {NOVA} high 20", "■ Bolt 3 max 20"])

    def test_a_builder_s_two_priced_plans_read_their_money_summed(self):
        # bolt: (12 points * $200 + 4 * $500) / 20 tasks / 100 * 12 / 52, and 16 / 20 points
        self.assertEqual(self.took(), {"Acme": "0.4 h  $0.16",
                                       "Bolt": "1.0 h  $0.51", "Crux": "0.5 h  –"})

    def test_a_plan_with_no_price_leaves_the_share_alone(self):
        self.assertEqual(self.took("EUR")["Bolt"], "1.0 h  0.8%")

    def test_euros_read_with_the_euro_sign(self):
        self.assertEqual(self.took("EUR")["Acme"], "0.4 h  €0.15")

    def test_the_team_s_line_says_what_a_merged_task_took_in_all_and_by_role(self):
        # crux reviewing 3 of the $500 plan's 4 points: 3 * $500 / 20 tasks / 100 * 12 / 52 to
        # the cent; the sum is the cents shown, though all of it, $0.669..., would read $0.67
        with used_home("executor", *["reviewer"] * 3) as home:
            self.assertEqual(self.priced(home=home)[:3], [
                f"{USED_TEAM} $0.66 a merged task",
                "  orchestrating  ━━━╸──────────    $0.16  building       ━━━━━━━───────    $0.33  "
                "reviewing      ━━━╸──────────    $0.17", ""])
            # the bars drop first, then the lines break between their clauses
            self.assertEqual(self.priced(columns=80, home=home)[1:3], [
                "  orchestrating $0.16   building $0.33   reviewing $0.17", ""])
            self.assertEqual(self.priced(columns=34, home=home)[:6], [
                "  Your team   20 tasks", "  100% merged", "  1.9 h of work and $0.66 a merged",
                "  task", "  orchestrating $0.16", "  building $0.33   reviewing $0.17"])

    def test_a_role_that_took_no_points_says_so_in_the_team_s_line(self):
        self.assertEqual(self.priced()[:3], [
            f"{USED_TEAM} $0.67 a merged task",
            "  orchestrating  ━━━╸──────────    $0.16  building       ━━━━━━━━━━╸───    $0.51  "
            "reviewing      ──────────────        –", ""])

    def test_a_plan_with_no_price_leaves_the_team_s_line_a_share(self):
        self.assertEqual(self.priced("EUR")[:3], [
            f"{USED_TEAM} 1.2% a merged task",
            "  orchestrating €0.15   building 0.8%   reviewing –", ""])


if __name__ == "__main__":
    unittest.main()
