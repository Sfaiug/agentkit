"""`Your runs` on `c` opens `config · your runs`: `ak models`'s
tables for new seats' team now, asking no board.
Black-box: `AK_BIN` in a terminal over TEAMS, with a dead proxy; fails against /bin/false."""

from contextlib import closing
import re
import sqlite3
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
import test_key_a_seats_own_changes_take_their_share_of_its_usage as owned
from test_key_models_json_week_meters import DAY, HOUR, THEN
from test_key_models_json_counts_tasks_by_team import history, run
import test_key_models_own_tables as tables
from test_key_models_own_tables import AT_40 as OWN_40, KEPT, home_of, reviews, used_home
from test_key_models_own_tables import TEAMS as OWN_TEAMS

KEYS = "  ↑↓ move   ␣ in the team or not   esc back"
ORCH_KEYS = "  ↑↓ move   esc back"    # on the orchestrator drawn in use
HEAD = "agentkit · config · your runs, last 30 days"
HEAD_40 = HEAD.replace("config · ", "")     # what gives way to the rest of it
# tests/test_key_models_own_tables.py's history but nova's orchestrating recorded at low and
# gale building 20 tasks, 10 live: each enough for a row here
TEAMS = [OWN_TEAMS[0], ("low", 20, 5, {"orchestrator_effort": "low"}),
         ("gale", 20, 10, OWN_TEAMS[2][3]), OWN_TEAMS[3]]
# `ak models` on 100 cells over TEAMS, as the screen draws it but for the lit row's `›`
AT_100 = """\
  Your team   44 tasks    52% merged    2.9 h of work a merged task

  orchestrates                tasks  merged           missed asks           time                 $
  ● Acme Nova 7 Plus high        24  ━━━━━━━╸──  75%            –              –                 –
  ○ Acme Nova 7 Plus low         20  ━━╸───────  25%            –              –                 –

  builds                      tasks  merged               reviews           time                 $
  ■ Bolt 3           max         44  ━━━━━─────  52%          2.1          1.9 h                 –
  □ gale             high        20  ━━━━━─────  50%          2.1          2.0 h                 –

  reviews                     tasks  merged           broke later           time                 $
  ■ Crux 2[          medium      44  ━━━━━─────  52%           0%          1.0 h                 –
  □ echo             medium      30  ──────────   0%            –         15.0 h          – in all
""".splitlines()
# and on 40, where a role's own columns, the bars, the tasks and the time went
AT_40 = [*OWN_40[:2], "", *OWN_40[2:5], "  ○ Acme Nova…  low        25%         –",
         *OWN_40[5:8], "  □ gale        high       50%         –", *OWN_40[8:]]
NOVA_40, BOLT_40, CRUX_40, ECHO_40 = (AT_40[n:n + 1] for n in (5, 9, 13, 14))
KEYS_40 = "  esc back"      # the last of the two lines KEYS takes there
FULL_40 = (40, len(AT_40) + 14)     # the tabs take two and the lit row's partners six


def body_lines(shown):
    """The lines from the team's to the last before the key line's, one line or two."""
    # not how many rows are out of view
    shown = ["" if re.fullmatch(r"(  [↑↓] (\d+ )?more)+", line) else line for line in shown]
    tabs = next((n + 2 for n, line in enumerate(shown) if "  Machines" in line), 2)
    shown = [*shown[:2], *shown[tabs:]]
    end = max((i for i in range(2, len(shown)) if not shown[i] and any(shown[i:])), default=2)
    # nor the lit row's partners under them
    end = next((i - 1 for i in range(3, end) if shown[i].startswith("──")), end)
    # and the lit row without its `›`, as `ak models` prints it
    return [line.replace("›", " ", 1) for line in shown[2 + (shown[2:3] == [""]):end]]


def upper(screen):
    """`screen` but the lit row's partners, which stand under a rule of their own."""
    return re.split(r"\n.*\n *[─-]{20}", screen)[0]


def counted(term, team, rows, *keys):
    """Press `keys`, then wait for `team`, as "Your team: 33 of 64" merged, and the rows `rows`."""
    lead, live, tasks = re.fullmatch(r"(.*): (?:(\d+) of )?(\d+)", team).groups()
    first = f"  {lead}   {tasks} tasks    {round(100 * int(live) / int(tasks))}% merged" if live \
        else f"  {lead}   no tasks yet"
    term.keys(*keys)
    return term.wait(lambda screen: f"\n{first}" in screen and rows == " ".join(
        map("".join, re.findall(r"(?m)^[ ›] ([●○■□]) .*?  +(\d+)(?:  .*)?$", upper(screen)))))


last_line = lambda shown: next((l for l in reversed(shown) if l), "")


def your_runs_drawn(screen, keys=ORCH_KEYS):
    """True once `config · your runs` has drawn its tables and cleared any taller page below."""
    return "\n  reviews " in screen and last_line(lines(screen)) == keys


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsScreen(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open_c(self, size=(100, 30)):
        term = Terminal(self.home, size=size, env=ENV)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        return term, lines(term.wait("Your runs"))

    def test_your_runs_shows_the_team_line_and_the_three_tables_headings(self):
        term, _ = self.open_c()
        term.keys("Escape")
        term.open("Your runs")
        shown = lines(term.wait(your_runs_drawn))
        self.assertTrue(shown[0].startswith(HEAD), shown[0])
        self.assertEqual((body_lines(shown), last_line(shown)), (AT_100, ORCH_KEYS))
        state = self.home.path / ".agentkit/state"
        self.assertEqual([n for n in ("boards.json", "matrix.json") if (state / n).exists()], [])
        # from its top, and on a page of one line the first orchestrator's, the highlighted row
        for rows, want, body in ((12, lambda s: "Your team" in s and "esc back" in s and "reviews " not in s, AT_100[:6]),
                                 (6, lambda s: s.startswith(HEAD) and "esc back" in s and "Your team" not in s, AT_100[3:4])):
            term.resize(100, rows)
            part = lines(term.wait(want))
            self.assertTrue(part[0].startswith(HEAD), part[0])
            self.assertEqual((body_lines(part), last_line(part)), (body, ORCH_KEYS))
        # a click on `Your runs` opens it too, and on 40 cells each row stays one line
        term, c_shown = self.open_c((40, 50))     # c shows its `Your runs` row on 50 lines
        row, col = next((i + 1, l.index("Your runs") + 1) for i, l in enumerate(c_shown) if "Your runs" in l)
        term.type(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m")
        phone = lines(term.wait(your_runs_drawn))
        self.assertTrue(phone[0].startswith(HEAD_40), phone[0])
        self.assertEqual(body_lines(phone), AT_40)


class TeamFirst(unittest.TestCase):
    setUp, open_c = YourRunsScreen.setUp, YourRunsScreen.open_c

    def test_a_mark_moves_no_row_whatever_the_lines_say_then(self):
        term, _ = self.open_c((70, 60))     # where `Marked together` takes one line more
        term.keys("Escape")
        term.open("Your runs")

        def rows(shown):        # the three tables'
            return [at for at, line in enumerate(lines(shown)) if set(line[:4]) & set("●○■□")][:6]
        opened = rows(term.wait(your_runs_drawn))
        self.assertEqual(len(opened), 6)
        for said, *keys in (("64 tasks ", "Down", "Down", "Down", "Space"),
                            ("20 tasks ", "Up", "Space"),       # gale's alone
                            ("no tasks yet", "Down", "Down", "Down", "Space", "Up", "Space")):
            term.keys(*keys)
            marked = term.wait(lambda shown: f"  Marked together   {said}" in shown)
            self.assertEqual(rows(marked), opened, said)


class ARowStaysOneLine(unittest.TestCase):
    setUp = YourRunsScreen.setUp

    def laid(self, width, *heads, bars=False):
        """`ak models` on `width` cells: six rows of one line, with their `bars` or without, the
        builders' table under `heads`, what the three share at one place."""
        shown = self.home.ak("models", env={**ENV, "COLUMNS": str(width)}).out.splitlines()
        tops = [line for line in shown if re.match("  (orchestrates|builds|reviews) ", line)]
        self.assertEqual(re.split("   *", tops[1].strip())[1:], [*heads], width)
        self.assertEqual(any("━" in line for line in shown), bars, width)
        for head in {"tasks", "merged", "time", "$"} & {*heads}:
            self.assertEqual(len({line.rindex(head) for line in tops}), 1, (width, head))
        self.assertEqual(sum(line[2:3] in [*"●○■□"] for line in shown), 6, width)
        return tops

    def test_narrower_a_role_s_own_columns_go_then_the_bars_the_tasks_and_the_time(self):
        self.laid(90, "tasks", "merged", "reviews", "time", "$", bars=True)
        self.laid(80, "tasks", "merged", "time", "$", bars=True)
        self.laid(64, "tasks", "merged", "time", "$")
        self.laid(40, "merged", "$")


class TablesUnderEachOther(unittest.TestCase):
    setUp, laid = YourRunsScreen.setUp, ARowStaysOneLine.laid

    def test_wide_the_three_are_laid_as_one_too(self):
        end = lambda line, head: line.rindex(head) + len(head)
        for width, review_heads in ((120, ["issues", "false alarms", "broke later"]),
                                    (105, ["false alarms", "broke later"])):
            tops = self.laid(width, "tasks", "merged", "passed 1st review", "reviews", "time", "$",
                             bars=True)
            self.assertEqual(re.split("   *", tops[2].strip())[3:-2], review_heads, width)
            self.assertEqual(len({end(t, h) for t, h in zip(
                tops, ("missed asks", "passed 1st review", "false alarms"))}), 1, width)
            self.assertEqual(end(tops[1], "reviews"), end(tops[2], "broke later"), width)
        tops = self.laid(100, "tasks", "merged", "reviews", "time", "$", bars=True)
        self.assertEqual(len({end(t, h) for t, h in zip(
            tops, ("missed asks", "reviews", "broke later"))}), 1)


class OlderModels(unittest.TestCase):
    """nova at low did 20 tasks, all reviewed by echo, which is not marked; hale and dale built 20
    each and are on `c` no longer; echo is marked to build, gale to review, and neither ever did."""
    def setUp(self):
        built = OWN_TEAMS[2][3]
        self.home = home_of([OWN_TEAMS[0], *((n, 20, 10, {**built, "executor": n}) for n in ("dale", "hale")),
                             ("dale-low", 20, 10, {**built, "executor": "dale", "executor_effort": "low"}),
                             ("low", 20, 5, {"orchestrator_effort": "low", "reviewer": "echo"})])
        self.addCleanup(self.home.close)
        akconfig.write(self.home, KEPT, orchestrator="nova", workers=["bolt", "echo"], reviewers=["crux", "gale"])

    def under(self, width):
        """What `ak models` says under the rows that build."""
        shown = self.home.ak("models", env={**ENV, "COLUMNS": str(width)}).out
        self.assertNotRegex(shown, "hale|dale")
        return shown.partition("■ Bolt")[2].partition("\n  reviews")[0].splitlines()[1:]

    def test_the_older_and_those_of_few_tasks_stand_in_one_line_where_they_fit(self):
        few = "under 20 tasks  echo high"
        self.assertEqual((self.under(64), self.under(40)), ([f"    + 2 older   {few}"], ["    + 2 older", f"    {few}"]))

    def test_those_of_few_tasks_are_told_apart_by_release_and_say_none_beside_an_effort(self):
        nova = {day: {"harness": "codex", "model": f"nova-3-202612{day}"} for day in ("01", "02")}
        akconfig.write(self.home, {**KEPT, **nova, "mimo": {"harness": "opencode", "model": "mimo-2"}},
                       orchestrator="nova", workers=["bolt", *nova, "mimo"], reviewers=["crux"],
                       extra='[defaults.role_choices.executor]\nmimo = ["none", "high"]')
        self.assertEqual(self.under(100), ["    + 2 older   under 20 tasks  Nova 3 high   Nova 3 high   Mimo 2 none, high"])

    def test_the_light_on_a_meter_takes_no_line_of_the_page(self):
        self.home.metered("anthropic", "openai")
        term = Terminal(self.home, size=(40, 20), env=ENV)
        term.open("Your runs")
        shown = body_lines(lines(term.wait("+ older models")))
        term.keys("Up")
        self.assertEqual(body_lines(lines(term.wait("⏎ open"))), shown)

    def test_plus_enter_and_a_click_show_the_older_ones_and_fold_them_again(self):
        config = self.home.path / ".agentkit/config.toml"
        written, term = config.read_bytes(), Terminal(self.home, size=(100, 30), env=ENV)
        term.open("Your runs")
        folded, shown = (lambda s: "+ 2 older " in s and "hale" not in upper(s),
                         lambda s: "− older " in s and "□ hale" in upper(s) and upper(s).count("□ dale") == 2)
        click = lambda text: next("".join(f"\x1b[<0;{line.index(text) + 1};{n}{end}" for end in "Mm")
                                  for n, line in enumerate(lines(term.screen()), 1) if text in line)
        term.wait(folded)
        for press, want in (("+", shown), ("+", folded), ("+ 2 older", shown), ("− older", folded), ("+ older models", shown),
                            ("hale", lambda s: "■ hale" in upper(s) and "□ dale" in upper(s) and "Marked together" in s),
                            ("+", lambda s: "■ hale" in upper(s) and "dale" not in s and "+ 1 older " in s),
                            ("hale", lambda s: folded(s) and "\n›   + 2 older " in s and "␣" not in s)):
            term.type(press if press == "+" else click(press))
            term.wait(want)
        for keys, want in ((("Enter",), shown), (["Down"] * 9, "›   under 20 tasks  gale high"), (("Enter", "Up"), "› □ echo")):
            term.keys(*keys)
            last = term.wait(want)
        self.assertTrue(shown(last) and config.read_bytes() == written)


class EachPartner(unittest.TestCase):
    """crux reviewed 44 tasks of bolt, 50 of gale, 19 of echo and 20 of hale, which `c` keeps no
    longer; echo, which is not marked, 50 of bolt and 5 of gale; 20 of bolt's given crux at low
    were never read, and 5 at no effort known, so they stand beside no reviewer.  Nova's count as
    its row does, under the reviewers marked, but at low, where that leaves none, under any."""
    PARTS = {
        "Acme Nova 7 Plus high with each builder": ["■ Bolt 3 max 49", "□ gale high 50",
                                                    "□ hale high 20"],
        "Acme Nova 7 Plus low with each builder": ["■ Bolt 3 max 20"],
        "Bolt 3 max with each reviewer": ["■ Crux 2[ medium 44", "□ echo medium 50",
                                          "□ Crux 2[ low 20"],
        "gale high with each reviewer": ["■ Crux 2[ medium 50"],
        "Crux 2[ medium with each builder": ["■ Bolt 3 max 44", "□ gale high 50",
                                             "□ hale high 20"],
        "echo medium with each builder": ["■ Bolt 3 max 50"]}

    def setUp(self):
        built = OWN_TEAMS[2][3]
        self.home = home_of([
            ("now", 44, 23, {}), ("gale", 50, 25, built), ("echo", 30, 0, {"reviewer": "echo"}),
            ("low", 20, 0, {"reviewer": "echo", "orchestrator_effort": "low"}),
            ("pale", 5, 0, {**built, "reviewer": "echo"}),
            ("few", 19, 9, {**built, "executor": "echo"}),
            ("hale", 20, 10, {**built, "executor": "hale"}), ("given", 20, 0, {
                "reviewer_effort": "low", "rounds_used": 0, "reviewer_seconds": 0}),
            ("ungiven", 5, 0, {"reviewer_effort": None, "rounds_used": 0, "reviewer_seconds": 0})],
            lambda name, *of: [] if "given" in name else reviews(name, *of))
        self.addCleanup(self.home.close)
        self.term = Terminal(self.home, size=(100, 46), env=ENV)
        self.term.open("Your runs")

    def part(self, title, *keys):
        """The lines from the rule over `title` to the key line, once `keys` show both there."""
        self.term.keys(*keys)
        shown = lines(self.term.wait(lambda s: f"\n  {title}\n" in re.sub(" +\n", "\n", s)
                                     and "esc back" in s))
        return shown, next(n for n, line in enumerate(shown) if line.strip() == title) - 1

    def test_the_lit_row_stands_with_each_partner_and_nothing_moves(self):
        at, step = set(), ()
        for title, partners in self.PARTS.items():
            shown, rule = self.part(title, *step)
            step = ("Down",)
            at.add((rule, shown.index(last_line(shown))))
            self.assertEqual(set(shown[rule]), {"─"})
            rows = [" ".join(line.split()) for line in shown[rule + 3:] if line[2:3] in [*"■□"]]
            self.assertEqual([row[:len(want)] for row, want in zip(rows, partners)], partners)
            self.assertEqual(len(rows), len(partners), title)
            if "Nova" in title:         # a check belongs to no builder
                self.assertIn("missed asks", shown[rule + 2])
                self.assertEqual(rows[0].split()[7:], ["–"] * 3)
            if title.startswith("Bolt"):        # none of echo's merged: no time or price of one
                self.assertEqual(rows[1].split()[-2:], ["–"] * 2)
            if title.startswith("gale"):        # `+ 1 older` is no model: gale's stay
                self.term.keys("Down")
                self.term.wait(lambda s: re.search(r"(?m)^› +\+ 1 older", s))
                self.assertEqual(self.part(title)[1], rule)
        self.assertEqual(len(at), 1, at)
        # echo marked too: gale's few tasks with it are named, nova's row and its partner count its
        shown, rule = self.part("gale high with each reviewer", "Space", *["Up"] * 3)
        self.assertEqual(shown[rule + 4:rule + 5], ["    under 20 tasks  echo medium"])
        shown, rule = self.part("Acme Nova 7 Plus high with each builder", *["Up"] * 3)
        self.assertRegex("\n".join(shown[:rule]), r"(?m)^› ● Acme Nova 7 Plus +high +79 ")
        self.assertRegex(shown[rule + 3], r"^  ■ Bolt 3 +max +79 ")
        # Both builders marked, gale did more with crux but nothing with nova at low.
        shown, rule = self.part("Crux 2[ medium with each builder",
                                *["Down"] * 3, "Space", "Down", "Down")
        self.assertEqual([" ".join(line.split()[:2]) for line in shown[rule + 3:rule + 5]],
                         ["■ gale", "■ Bolt"])
        shown, rule = self.part("Acme Nova 7 Plus low with each builder", *["Up"] * 4)
        self.assertEqual(shown[rule + 4], "    under 20 tasks  gale high")

    def test_on_a_short_screen_the_part_is_scrolled_to(self):
        self.term.resize(40, 60)
        self.part("Acme Nova 7 Plus high with each build…")     # cut to the page
        self.term.resize(100, 16)
        self.term.wait(lambda s: "orchestrates" in s and "echo" not in s and "with each" not in s)
        shown, rule = self.part("echo medium with each builder", *["Down"] * 6)
        self.assertIn("Bolt 3", shown[rule + 3])


class EndsWithItsTables(owned.WeekMeters):
    seat, turn = owned.run_usage.ModelsJsonRunUsage.seat, owned.run_usage.ModelsJsonRunUsage.turn
    def test_an_amount_is_what_a_rows_tasks_took_and_nothing_else(self):
        self.read(50, 0)
        self.seat(45, 300_000, orchestrator="nova", effort="high")
        self.read(40, 30)
        tasks = [run(f"fix-{n}", 2, executor_effort="high", reviewer="anvil") for n in range(20)]
        history(self.home, [*tasks, *(owned.own(f"pr-{n}", 10) for n in range(10))], [])
        self.turn(35, (9, 0, 0, 0), run_id="fix-0", model="anvil", account="new")   # of no rate
        self.answer(owned.TABLES)
        self.assertIn("\n  orchestrating 1.0%   building –*   reviewing –\n",
                      self.home.ak("models", env=ENV).out)


class OwnTimeAndPrice(unittest.TestCase):
    """Over used_home's team now, each row says the time and price of its role alone, and the three
    as they show them add up to the team's line."""
    def check(self, team, cells, sql):
        with used_home("reviewer", merged=17) as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.executescript(sql)
            shown = tables.ModelsOwnTables().priced(home=home)
        self.assertEqual(shown[0], f"  Your team   20 tasks    85% merged    {team}")
        self.assertEqual([re.split("   *", line)[-2:] for line in shown
                          if line.startswith(("  ●", "  ■"))], cells)

    def test_the_roles_week_shares_add_up_to_the_team(self):
        self.check("2.3 h of work and 1.3% a merged task",
                   [["0.5 h", "0.4%"], ["1.2 h", "0.7%"], ["0.6 h", "0.2%"]],
                   "UPDATE meter_readings SET plan = 'team'")

    def test_without_rates_the_team_and_each_role_show_a_marked_dash(self):
        self.check("2.3 h of work and –* a merged task",
                   [["0.5 h", "–*"], ["1.2 h", "–*"], ["0.6 h", "–*"]],
                   "DELETE FROM meter_readings")


class FalseAlarmsAndMissedAsks(unittest.TestCase):
    """Of the findings crux's reviews handed in, ak's replays none, the false are the notes whose
    proof passed on the reviewed commit and each given up once disputed, however often; missed
    asks are what each job's first done check found missing, a mean over the jobs."""
    def test_each_counts_what_its_name_says(self):
        found = [(f"fix-now-{n}", "a.py", n, "finding", 1, None, None) for n in range(20)]
        found += [("fix-now-0", "b.py", 1, "note", 0, None, None),     # passed: false
                  ("fix-now-0", "c.py", 1, "note", 1, None, None),     # failed: no finding
                  ("fix-now-0", "d.py", 1, "note", 0, "fixed", None),  # ak's replay: none
                  *(("fix-now-1", "a.py", 1, "dispute", None, None, outcome)
                    for outcome in ("conceded", None, "dropped"))]     # given up: false once
        # nine one-check jobs of 36 gaps, then a job begun before the window and ended by a clean
        # check, and the one after it
        checks = [(f"s{n}", THEN - HOUR, n) for n in range(9)] + [
            ("acme", THEN - 40 * DAY, 3), ("acme", THEN - HOUR, 2), ("acme", THEN - 60, 0),
            ("acme", THEN, 6)]
        with home_of([("now", 20, 20, {})], findings=[]) as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.executemany("INSERT INTO findings (run_id, path, line, kind, commit_exit, "
                               "replayed, outcome, handed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                               [(*row, "dispute" if row[3] == "dispute" else "finding")
                                for row in found])
                db.execute("CREATE TABLE done_checks (session, model, effort, at, gaps, "
                           "orchestrator_harness, orchestrator_model)")
                db.executemany("INSERT INTO done_checks VALUES (?, 'nova', 'high', ?, ?, "
                               "'claude', 'nova')", checks)
            shown = home.ak("models", env={**ENV, "COLUMNS": "120"}).out.splitlines()
        nova, crux = (next(line.split() for line in shown if line.startswith(f"  {mark}"))
                      for mark in ("● Acme", "■ Crux"))
        # 42 gaps over 10 jobs, 2 false of 21 findings
        self.assertEqual((nova[-3], crux[-5]), ("4.2", "10%"))


if __name__ == "__main__":
    unittest.main()
