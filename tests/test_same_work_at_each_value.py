"""What launches took at each value of a setting: kept with the hourly count, told by Settings."""

from collections import Counter
from contextlib import closing
from fractions import Fraction
import gc
import json
import re
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import (config, kept_count, ledger, matrix, menu, own, same_work, settings_page,
                      terminal)
from agentkit.rates import Usage
from test_key_models_json_counts_tasks_by_team import FAILED, NOW, raw_history, run

HOUR = 3600
SETTINGS = ("executor_lines", "review_rounds", "extra_rounds", "rescope_findings")


def points(number):
    used = Usage()
    used.points["acme", "pro", "acme-1"], used.unrated["acme-2"] = number, 10 * number
    used.valued["acme-1"] = 2000 * number
    return used


def launch(name, *rounds, limits=(300, 3, 2, 6), lines=260, days=1, checks=0, **fields):
    """An hour's wait for a slot, two hours per build, one per review, three to land once passed,
    one point per hour worked. None means no findings row."""
    passed = rounds[-1][-1] == 0
    row = run(name, days, first_review_lines=lines, policy=json.dumps(dict(zip(SETTINGS, limits))),
              **{"executor_model": "bolt-1", **({} if passed else FAILED), **fields})
    at, reviews, turns = row["started_at"] + HOUR, [], []

    def work(phase, hours):
        nonlocal at
        at += hours * HOUR
        turns.append(((name, phase, at), points(hours)))
    for number, lefts in enumerate(rounds, 1):
        work("executor", 2)
        for left in lefts:
            work("reviewer", 1)
            # what it left stands in its findings, a replay's too, not in its `blocking`
            reviews.append(((name, number, "high", "FAIL" if left != 0 else "PASS", 0), left, at))
    work("done-when", checks)
    return {**row, "finished_at": at + 3 * HOUR * passed, **fields}, reviews, turns


class SameWork(Sandbox):
    def counted(self, *launches, seats=None):
        """[(builder or orchestrator, launches, {setting: {value: (merged, hours, points)}})]."""
        runs, *rest = zip(*launches)
        reviews, turns = (sum(each, []) for each in rest)
        (home := self.root / ".agentkit").mkdir(exist_ok=True)
        (home / "history.db").unlink(missing_ok=True)
        found = [((review[0], outcome), f"{review[0]}-{index}", at)
                 for index, (review, left, at) in enumerate(reviews) if left is not None
                 for outcome in [None] * left + ["upheld"]]
        raw_history(SimpleNamespace(path=self.root), runs, [review for review, *_ in reviews],
                    [finding for finding, *_ in found])
        with closing(sqlite3.connect(home / "history.db")) as db, db:
            db.executemany("UPDATE findings SET replayed=1, review_id=?, at=? WHERE rowid=?",
                           [(review, at, row) for row, (_, review, at) in enumerate(found, 1)])
        count = lambda _cfg, **ask: (None, {}, {}, *ledger.counted(dict(turns), seats, **ask)[1:])
        with patch.object(config, "HOME", home), patch.object(matrix, "counted", count):
            kept_count.build({"providers": {}}, until=NOW, quiet=False)
        teams = []
        for team in json.loads((config.STATE / kept_count.SAME_WORK).read_text())["teams"]:
            counts, at = set(), {}
            for setting, value, sums in team["at"]:
                sums = {str(key): took for key, took in sums}
                merged, spent = sums["merged"], sums["['acme', 'pro']"]
                self.assertEqual((sums["lines"], sums["['acme-2']"], sums["rated"]), (
                    runs[0]["first_review_lines"] * merged, [10 * spent, 1], [2000 * spent, 1]))
                if sums["launches"] == 1:
                    self.assertEqual(sums["lost"], sums["hours"] * (not merged))
                counts.add(sums["launches"])
                at.setdefault(setting, {})[value] = merged, sums["hours"], spent
            teams.append(((team["executor"] or team["orchestrator"])["name"], counts, at))
        return teams

    def test_a_launch_ends_where_ak_would_have_ended_it_at_each_value(self):
        one, two, three, four = ((0, 1 + 3 * rounds, 3 * rounds) for rounds in range(1, 5))
        merged, again, landed, stuck, left = (
            (1, 19, 15), (1, 16, 12), (1, 15, 11), (0, 6, 5), (0, 7, 3))
        for name, went, *cuts in (
                ("each round leaves one less", launch("fix-api", (4,), (3,), (2,), (1,), (0,)),
                 [merged], [one, two, merged], [three, four, merged], [one] * 4 + [merged] * 2),
                ("extra rounds from the first", launch("fix-api", (2,), (1,), (1,), (1,), (0,)),
                 [merged], [three, four, merged], [three, four, merged], [one] * 2 + [merged] * 4),
                ("a later round leaves more", launch("fix-api", (2,), (5,), (1,), (0,)), [again],
                 [two, two, again], [three, again, again], [one] * 2 + [two] * 3 + [again]),
                ("both landings were reviewed", launch("fix-api", (0, 3), (0, 2), (0,)), [landed],
                 [(0, 5, 4), landed, landed], [landed] * 3, [landed] * 6),
                ("an older rule let it go on", launch("fix-api", (6,), (0,)),
                 [one], [one] * 3, [one] * 3, [one] * 6),
                ("its checks failed after the review", launch("fix-api", (3,), checks=2),
                 [stuck], [one] + [stuck] * 2, [stuck] * 3, [one] * 3 + [stuck] * 3),
                ("it passed and never merged", launch("fix-api", (0,), **FAILED),
                 [left], [left] * 3, [left] * 3, [left] * 6)):
            with self.subTest(name):
                (_, _, at), = self.counted(went)
                self.assertEqual(at, {
                    setting: dict(zip(values, cut)) for setting, values, cut in zip(
                        SETTINGS, ([260], range(1, 4), range(3), range(1, 7)), cuts)})

    def test_a_launch_counts_under_its_size_and_at_no_value_it_cannot_speak_for(self):
        for rounds, lines, limits, *values in (
                ([(0,)], 0, (300, 1, 0, 0), [10], [1], [0]),
                ([(0,)], 51, ("no limit", 25, 0, 30), [60], [*range(1, 26)], [0], [*range(1, 31)]),
                # its checks failed it, not its review: at no extra round it ends nobody knows when
                ([(None,), (0,)], 300, (300, 1, 1, 1), [300], [1], [1], [1])):
            (_, _, at), = self.counted(launch("fix-api", *rounds, lines=lines, limits=limits))
            self.assertEqual([*map(list, at.values())], values)

    def test_a_counted_task_s_launches_count_for_its_first_one_s_team_and_an_own_change_s_apart(self):
        *teams, own = self.counted(
            launch("fix-api", (3,), days=31), launch("api-again", (0,), change="fix-api"),
            launch("fix-docs", (0,), kind="follow-up"), launch("fix-mail", (0,), lines=None),
            launch("fix-log", (0,), final_state="stopped"), launch("fix-web", (0,), limits=()),
            launch("fix-app", (3,), days=2),
            launch("fix-again", (0,), change="fix-app", kind="repair"),
            launch("no-end", (0,), change="fix-app", finished_at=None),
            launch("app-again", (0,), change="fix-app", executor="crux", executor_model="crux-1"),
            launch("fix-kit", (0,), executor="crux", executor_model="crux-1"),
            launch("own", (3,), (0,), kind="seat PR", own_orchestrator="dart"))
        self.assertEqual([team[:2] for team in teams], [("bolt", {2}), ("crux", {1})])
        self.assertEqual(own, ("dart", {1}, {"orchestrator_lines": {260: (1, 8.75, 6)}}))

    def test_launches_split_what_their_seat_spent_on_the_task_and_keep_it_when_cut(self):
        (_, _, at), own = self.counted(
            launch("fix-api", (3,), (3,)), launch("again", (3,), (0,), change="fix-api"),
            launch("off", (0,), change="fix-api", limits=()),
            # past a round that passed ak gives an own change no extra one
            launch("own", (0, 2), (0,), limits=(300, 1, 2, 6), kind="seat PR",
                   own_orchestrator="nova", own_orchestrator_effort="high"),
            # its own turns took 5, its final checks 3
            seats=({("nova", "high"): points(5), ("nova", "high", "reviewer"): points(3)}, (), ()))
        self.assertEqual(at["review_rounds"], {1: (0, 8, 10), 2: (1, 17, 16), 3: (1, 17, 16)})
        self.assertEqual(own, ("nova", {1}, {"orchestrator_lines": {260: (0, 5, 8)}}))

    def test_a_launch_s_hours_are_those_of_an_average_day(self):
        web = launch("fix-web", (3,), (3,), (0,), checks=6, days=2)
        row = web[0]
        row.update(merge_observed_at=row["finished_at"], finished_at=row["finished_at"] + HOUR)
        teams = self.counted(       # 7 and 13 hours on one day, 19 on another: 13 on average
            launch("fix-api", (0,), executor="crux", executor_model="crux-1"),
            launch("fix-docs", (3,), (3,), (0,)), web)
        self.assertEqual([(name, at["executor_lines"][260]) for name, _, at in teams],
                         [("crux", (1, 9.1, 3)), ("bolt", (2, 29.9, 24))])

    def test_how_many_tasks_ran_at_once_is_the_hours_they_took_over_each_session_s_own(self):
        own = {"kind": "seat PR", "own_orchestrator": "dart"}
        for session, other, at_once in (("acme", {}, 2), ("acme", {"days": 2}, 1), (None, {}, 1),
                                        (None, {"session": "fix-api"}, 1),
                                        ("acme", {"session": "fix-web"}, 1), ("acme", own, 1)):
            self.counted(launch("fix-api", (0,), session=session),
                         launch("fix-docs", (0,), **{"session": session, **other}))
            kept = json.loads((config.STATE / kept_count.SAME_WORK).read_text())
            self.assertEqual(kept["at_once"], at_once)


class SameWorkAtEachValue(unittest.TestCase):
    def test_lines_take_their_share_of_launches_their_hours_over_how_many_ran_at_once(self):
        at = lambda value, n, merged, lines, hours: {("executor_lines", value): Counter({
            "launches": n, "merged": merged, "lines": lines, "hours": hours, "lost": n - merged,
            ("acme", "x"): 2 * n})}
        teams = [{"at": at(40, 3, 2, 100, 6)}, {"at": {**at(50, 2, 2, 100, 4), **at(60, 1, 0, 0, 2)}}]
        sums, tenth = same_work.summed(teams, "executor_lines", [40, 50]), Fraction(1, 10)
        self.assertEqual(same_work.done(sums, 2, 1000), (25, 5, 25, tenth, {("acme", "x"): 50}))
        self.assertEqual(same_work.done(sums, 40, 1000)[2], 2)      # all at once, as one takes
        half = at(260, 39, 12, 3120, 78)["executor_lines", 260]
        self.assertEqual(same_work.done(half, 2, 1000)[0], 12.5)
        self.assertEqual(same_work.done(sums), (1.25, 0.25, 2.5, tenth, {("acme", "x"): 2.5}))
        self.assertIsNone(same_work.done(same_work.summed(teams, "executor_lines", [60]), 1, 1000))
        self.assertEqual(same_work.counted([]), ([], 1))     # none ran: not tried, yet counted


class TablesAtEveryWidth(Sandbox):
    def test_a_count_of_a_wrong_type_or_none_of_this_version_reads_as_none(self):
        text = ('{"at_once":2,"teams":[{"orchestrator":null,"executor":null,"reviewer":null,"at":[['
                '"lines",300,[["merged",30],["rated",[7,2]],[["a","b"],9]]]]}],"version":%d}'
                ) % kept_count.VERSION
        for old, new in (("", ""), ("300", '"300"'), ("300", "null"), ("30]", "NaN]"), ("null", "3"),
                         ("9]", "1e999999999]"), ("9]", "1e%d]" % 10 ** 18), ("2,", "0,"),
                         ("30]", "[30,1]]"), ("9]", "[9,1]]"), ("[7,2]", "3.5"), ("[7,2]", "[7]"),
                         ('"rated"', "[3]"), ("[7,2]", "[7,0]"), ("[7,2]", "[1e-999999999,1]"),
                         ("[7,2]", "[7,null]"), ("[7,2]", "[true,1]"), ("[7,2]", "[7,true]"),
                         ("[7,2]", "[-7,1]"), ("[7,2]", "[7,-1]"),
                         ("[7,2]", "[%d,1]" % 10 ** 18),
                         ("2,", "1e-999999999,"), ('"at_once":2,', ""),
                         ('"version":', '"version":1'), ("}]", "")):
            (self.root / "kept.json").write_text(text.replace(old, new, 1))
            self.assertEqual(kept_count._same_work(self.root / "kept.json") is None, bool(old), new)

    def test_a_price_is_marked_at_exactly_a_hundredth_of_tokens_its_seat_s_changes_share(self):
        held = {**config.host_policy({}), settings_page.PAUSE: False}
        for rated, mark in (33, "*"), (34, ""):
            at = {("executor_lines", size): Counter({("openai", "pro"): 9, ("nova-8",): Fraction(1, 3)},
                                                    launches=20, merged=20, lines=20 * size, hours=20,
                                                    rated=Fraction(rated)) for size in (290, 300)}
            kept_count.write_same_work([{**dict.fromkeys(ledger.ROLES), "at": at}], 1)
            tables = settings_page._tables(self.cfg, held, kept_count.same_work())
            figures, = [row for row in tables["executor_lines"][1][0][1] if type(row) is tuple]
            self.assertEqual((re.sub(r"[\d.]+", "", figures[5]), figures[6]), (mark, {"nova-8"} if mark else set()))

    def test_the_collector_waits_while_it_is_read_and_is_as_it_was_after(self):
        """Half of Settings' first opening after a count went into garbage never there."""
        team = {**dict.fromkeys(ledger.ROLES), "at": {
            ("executor_lines", value): Counter({("plan", str(value)): 1}) for value in range(99)}}
        file, sweeps = config.STATE / kept_count.SAME_WORK, []
        saw = lambda phase, _info: sweeps.append(phase)
        gc.callbacks.append(saw)
        for undo, *args in ((gc.callbacks.remove, saw), (gc.enable,),
                            (gc.set_threshold, *gc.get_threshold())):
            self.addCleanup(undo, *args)
        gc.set_threshold(10)
        for turned, text, kept in ((gc.enable, None, ([team], 1)), (gc.disable, None, ([team], 1)),
                                   (gc.enable, "{", None)):
            kept_count.write_same_work([team], 1)
            text and file.write_text(text)
            turned()
            was, at = gc.isenabled(), len(sweeps)
            read = kept_count._same_work(file)
            self.assertLess(len(sweeps) - at, 4)        # one may follow
            self.assertEqual((read, gc.isenabled()), (kept, was))

    def test_hours_money_and_their_heading_stand_the_rest_goes_bars_held_up_tasks_go_through(self):
        took = lambda n, merged, hours, lost, *plan: Counter(
            dict(plan), launches=n, merged=merged, lines=100 * merged, hours=hours, lost=lost)
        pro = ("openai", "pro"), 9
        at = {("executor_lines", size): took(*figures) for size, *figures in (
            (150, 30, 20, 42, 20, (("acme", "x"), 5)), (200, 30, 20, 42, 20),
            (300, 30, 15, 63, 30, pro), (360, 19, 10, 9, 1), (2000, 1, 1, 1, 1))}
        at["review_rounds", 3] = took(30, 20, 700, 10, (pro[0], 18000))
        at["review_rounds", 3].update({"rated": 99, ("nova-8",): Fraction(1, 2), ("gale",): Fraction(1, 2)})
        held = {**config.host_policy({}), settings_page.PAUSE: False}
        team = {**dict.fromkeys(("orchestrator", "executor", "reviewer")), "at": at}
        tables, bare = (settings_page._tables(self.cfg, held, kept) for kept in (([team], 2), None))
        styled = lambda text, kind: text and f"\x1b[{31 + (kind == 'amber')}m{text}\x1b[0m"
        plain = lambda line: re.sub(r"\x1b\[[0-9;]*m", "", line)
        for utf8, sign in ((True, "$"), (True, "€"), (False, "EUR")):
            seen, fill = 4, "━" if utf8 else "="
            for width in range(120, 39, -1):
                with patch.object(terminal, "utf8", return_value=utf8), \
                        patch.object(terminal, "styled", styled), self.subTest(sign, width=width):
                    drawn = {key: settings_page._table(key, tables, held, width, sign)
                             for key in SETTINGS}
                    rows = {key: [plain(line) for line in lines] for key, (_, lines, _) in drawn.items()}
                    heads = {" ".join(map(plain, heading)) for heading, _, _ in drawn.values()}
                    self.assertEqual(len(heads), 1)         # as tall, each column in its place
                    head, coloured = heads.pop().split(), drawn["executor_lines"][1][5]
                    there = [name in head for name in ("through", "tasks", "held")]
                    there.append(fill in rows["executor_lines"][5])
                    self.assertEqual(there, sorted(there, reverse=True))
                    self.assertLessEqual(sum(there), seen)      # none comes back
                    seen = sum(there)
                    self.assertLessEqual({*"all of it done after".split(), sign}, {*head})
                    for key, (heading, lines, note) in drawn.items():
                        self.assertEqual(bool(note), key == "review_rounds")
                        self.assertLessEqual(max(map(terminal.cells, (*heading, *lines, *note))), width)
                    self.assertEqual([rows["executor_lines"][n].split()[-3:] for n in (0, 2, 5, 7)], [
                        ["not", "tried", "yet"], [*rows["executor_lines"][3].split()[-3:-2], "10.5", "h"],
                        ["21.0", "h", "2.77"], ["too", "few", "yet"]])
                    self.assertEqual(rows["review_rounds"][2].split()[-3:], ["175.0", "h", "4153.85*"])
                    if bar := rows["executor_lines"][5].count(fill):    # 21.0 h, 10 of them held up
                        self.assertEqual(len(drawn["executor_lines"][0]), 1)
                        self.assertEqual(len("".join(re.findall(f"\x1b\\[32m({fill}+)", coloured))),
                                         round(10 * bar / 21))
                        self.assertEqual(max(row.count(fill) for row in rows["review_rounds"]), bar)
                    said = settings_page._table("executor_lines", bare, held, width, sign)[0]
                    self.assertLessEqual({"not", "counted", "yet", sign},
                                         {*" ".join(map(plain, said)).split()})

    def test_a_table_s_note_names_the_models_its_marked_prices_leave_out(self):
        took = lambda lacks: Counter({("openai", "pro"): 9, **lacks}, launches=20, merged=20,
                                     lines=2000, hours=20, rated=100)
        kept_count.write_same_work([{**dict.fromkeys(ledger.ROLES), "at": {
            ("executor_lines", 300): took({("nova",): 2, ("gale",): 1, ("bolt",): 0}),
            ("executor_lines", 250): took({("nova",): 1, (None,): 1}),
            ("executor_lines", 200): took({("bolt",): 0.5}),
            ("review_rounds", 3): took({("bolt",): 0.5})}}], 1)
        held = {**config.host_policy({}), settings_page.PAUSE: False}
        tables = settings_page._tables(self.cfg, held, kept_count.same_work())
        note = lambda key: settings_page._table(key, tables, held, 120, "$")[2]
        self.assertEqual(note("executor_lines"), [
            "  * Usage leaves out tokens with no rate yet for Gale, Nova, an unknown model."])
        self.assertEqual(note("review_rounds"), [])

    def test_a_price_too_wide_for_the_table_takes_its_mark_and_note_with_it(self):
        held = {**config.host_policy({}), settings_page.PAUSE: False}
        price = "123456789012345678901234.56*"
        row = ("20", Fraction(1), "0", Fraction(30), 0, price, {"nova-8"})
        tables = {"review_rounds": ([(3, "3 reviews")], [("by every team", [row])])}
        for width, fits in (40, False), (60, True):
            head, rows, note = settings_page._table("review_rounds", tables, held, width, "$")
            self.assertLessEqual(max(map(terminal.cells, (*head, *rows, *note))), width)
            self.assertEqual(("$" in "".join(head), price in rows[0], bool(note)), (fits,) * 3)

    def test_an_orchestrator_s_changes_lose_bars_money_hours_then_the_builder_s_beside_them(self):
        took = lambda n, merged, hours, points=9: Counter(
            {("openai", "pro"): points}, launches=n, merged=merged, lines=9 * merged, hours=hours)
        team = {**dict.fromkeys(("orchestrator", "executor", "reviewer")), "at": {
            ("orchestrator_lines", 10): took(21, 10, 10), ("executor_lines", 10): took(20, 0, 10),
            ("orchestrator_lines", 40): took(30, 24, 60), ("orchestrator_lines", 70): took(19, 9, 9),
            ("executor_lines", 40): took(20, 15, 18),
            ("executor_lines", 70): took(20, 10, 15, 26_000_000)}}
        team["at"]["executor_lines", 70].update({"rated": 99, ("nova-8",): 1})
        held = {**config.host_policy({}), settings_page.PAUSE: False}       # 50 in force
        tables, bare = (settings_page._tables(self.cfg, held, kept) for kept in (([team], 2), None))
        styled = lambda text, kind: text and f"\x1b[{2 if kind == 'dim' else 37}m{text}\x1b[0m"
        plain = lambda line: re.sub(r"\x1b\[[0-9;]*m", "", line)
        dim = lambda line: re.findall(r"\d+%", "".join(re.findall(r"\x1b\[2m([^\x1b]*)", line)))
        for utf8, sign in ((True, "€"), (False, "EUR")):
            seen, fill = 4, "━" if utf8 else "="
            for width in range(120, 39, -1):
                with patch.object(terminal, "utf8", return_value=utf8), \
                        patch.object(terminal, "styled", styled), self.subTest(sign, width=width):
                    (heading, rows, note), (none, _, _) = (settings_page._beside(
                        "orchestrator_lines", one, held, width, sign) for one in (tables, bare))
                    head, said = " ".join(map(plain, heading)).split(), [*map(plain, rows)]
                    there = [name in head for name in ("builder", "merged", sign)] + [fill in said[3]]
                    if there[3] and utf8:      # 10 of 21 is short of half, even when 48% rounds up
                        self.assertIn("━━━━━╸──────  48%", said[0])
                        self.assertTrue(said[0].endswith("too few yet"))
                    self.assertEqual(there, sorted(there, reverse=True))
                    self.assertLessEqual(sum(there), seen)      # none comes back
                    seen = sum(there)
                    self.assertEqual(bool(note), there[2])
                    self.assertLessEqual(max(map(terminal.cells, (*heading, *rows, *none, *note))), width)
                    side = lambda share, hours, money: [share, *[hours, "h"] * there[1],
                                                        *[money] * there[2]]
                    self.assertEqual([re.sub("[━╸─=-]", "", said[n]).split()[5:] for n in (3, 4, 6)], [
                        side("80%", "2.5", "0.17") + side("75%", "1.2", "0.28") * there[0],
                        ["not", "tried", "yet"] * (1 + there[0]),
                        ["too", "few", "yet"] + side("50%", "1.5", "1200000.00*") * there[0]])
                    # who does not do changes of that size now: a builder up to 50 lines
                    self.assertEqual([dim(rows[3]), dim(rows[6])], [["75%"] * there[0], []])
                    self.assertLessEqual({"not", "counted", "yet"},
                                         {*" ".join(map(plain, none)).split()})

    def test_both_sides_count_today_s_marks_or_both_everyone_s(self):
        now = {role: own.model_row(next(iter(ones))) for role, ones in
               menu.team_over(self.cfg, self.cfg["defaults"])[1].items()}
        nobody, held = dict.fromkeys(now), {**config.host_policy({}), settings_page.PAUSE: False}
        ours = [("done by the orchestrator", "1.0"), ("done by a builder", "1.0")]
        every = [("done by any orchestrator", "2.0"), ("done by any builder", "2.0")]
        for limit, sizes, own_changes, tasks, said in (
                (50, (40, 50), 20, 20, ours), (50, (40, 50), 19, 20, every),
                (50, (40, 50), 20, 19, every), (45, (40, 50), 20, 20, ours),
                ("no limit", (230, 240), 20, 20, ours), ("no limit", (220, 250), 20, 20, every)):
            held["orchestrator_lines"] = limit
            took = lambda hours, n, *keys: {(f"{key}_lines", size): Counter(
                launches=n, merged=n, lines=9 * n, hours=hours * n) for key in keys for size in sizes}
            teams = [{**nobody, "orchestrator": now["orchestrator"],
                      "at": took(1, own_changes, "orchestrator")},
                     {**now, "orchestrator": None, "at": took(1, tasks, "executor")},
                     {**nobody, "at": took(3, 20, "orchestrator", "executor")}]
            sides = settings_page._tables(self.cfg, held, (teams, 1))["orchestrator_lines"][1]
            hours = lambda figures: next(row[3] for row in figures if type(row) is tuple)
            self.assertEqual([(whose, own.fixed(hours(figures), 1)) for whose, figures in sides], said)

    def test_a_typed_limit_cannot_split_a_count_of_ten_lines(self):
        held = {**config.host_policy({}), settings_page.PAUSE: False,
                "orchestrator_lines": 45, "executor_lines": 275}
        team = {**dict.fromkeys(("orchestrator", "executor", "reviewer")), "at": {
            (key, ledger._upto(size, same_work.LINES)): Counter(
                launches=30, merged=24, lines=24 * size, hours=60)
            for key, size in (("orchestrator_lines", 42), ("executor_lines", 272))}}
        tables = settings_page._tables(self.cfg, held, ([team], 1))
        for key, draw, name in (("orchestrator_lines", settings_page._beside, "41 to 50 lines"),
                                ("executor_lines", settings_page._table, "tasks of 251 to 300 lines")):
            with patch.object(terminal, "colour_depth", return_value=0):
                lines = draw(key, tables, held, 120, "$")[1]
            self.assertIn(f"{held[key]} lines", [line[4:] for line in lines])
            counted, = [line for line in lines if "80%" in line]
            self.assertIn(name, counted)

    def test_an_orchestrator_s_rows_are_the_sizes_between_its_steps(self):
        names = lambda now: [name for _, name in settings_page._rows(
            "orchestrator_lines", {"orchestrator_lines": now})]
        self.assertEqual(names(0), ["off", "up to 10 lines", "11 to 20 lines", "21 to 30 lines"])
        self.assertEqual(names(310)[::22], ["101 to 110 lines", "321 to 330 lines"])


if __name__ == "__main__":
    unittest.main()
