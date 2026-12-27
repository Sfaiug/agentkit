"""What launches took at each value of a setting, as kept with the hourly count."""

from contextlib import closing
from fractions import Fraction
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import Sandbox
from agentkit import config, kept_count, ledger, matrix
from agentkit.rates import Usage
from test_key_models_json_counts_tasks_by_team import FAILED, NOW, raw_history, run

HOUR = 3600
SETTINGS = ("executor_lines", "review_rounds", "extra_rounds", "rescope_findings")


def points(number):
    used = Usage()
    used.points["acme", "pro", "acme-1"], used.unrated["acme-2"] = Fraction(number), 10 * number
    return used


def launch(name, *rounds, limits=(300, 3, 2, 6), lines=260, days=1, checks=0, **fields):
    """A launch an hour in line.  Each of `rounds` built for 2 h and was reviewed for one per number
    of findings a review left: two where its landing was reviewed, None where no row says when.
    Then its checks ran for `checks` hours, or it merged in three.  An hour worked took a point."""
    passed = rounds[-1][-1] == 0
    row = run(name, days, first_review_lines=lines, policy=json.dumps(dict(zip(SETTINGS, limits))),
              **{"executor_model": "bolt-1", **({} if passed else FAILED), **fields})
    at, reviews, turns = row["started_at"] + HOUR, [], []
    phases = [(name, "slot wait", at - HOUR, at)]

    def work(phase, hours):
        nonlocal at
        phases.append((name, phase, at, at := at + hours * HOUR))
        turns.append(((name, phase, at), points(hours)))
    for number, lefts in enumerate(rounds, 1):
        work("executor", 2)
        for left in lefts:
            work("reviewer", 1)
            # what it left stands in its findings, a replay's too, not in its `blocking`
            reviews.append(((name, number, "high", "FAIL" if left != 0 else "PASS", 0), left, at))
    work("done-when", checks)
    if passed:
        phases += [(name, "merge wait", at, at + 2 * HOUR),
                   (name, "merge", at + HOUR, at + 3 * HOUR)]
    return row, reviews, phases, turns


class SameWork(Sandbox):
    def counted(self, *launches, seats=None):
        """[(builder or orchestrator, launches, {setting: {value: (merged, hours, points)}})]."""
        runs, *rest = zip(*launches)
        reviews, phases, turns = (sum(each, []) for each in rest)
        (home := self.root / ".agentkit").mkdir(exist_ok=True)
        (home / "history.db").unlink(missing_ok=True)
        found = [((review[0], outcome), f"{review[0]}-{index}", at)
                 for index, (review, left, at) in enumerate(reviews) if left is not None
                 for outcome in [None] * left + ["upheld"]]
        raw_history(SimpleNamespace(path=self.root), runs, [review for review, *_ in reviews],
                    [finding for finding, *_ in found])
        with closing(sqlite3.connect(home / "history.db")) as db, db:
            db.execute("CREATE TABLE phases (run_id, phase, started_at, ended_at)")
            db.executemany("INSERT INTO phases VALUES (?, ?, ?, ?)", phases)
            db.executemany("UPDATE findings SET replayed=1, review_id=?, at=? WHERE rowid=?",
                           [(review, at, row) for row, (_, review, at) in enumerate(found, 1)])
        count = lambda _cfg, **ask: (None, {}, {}, *ledger.counted(dict(turns), seats, **ask)[1:])
        with patch.object(config, "HOME", home), patch.object(matrix, "counted", count):
            kept_count.build({}, until=NOW, quiet=False)
        teams = []
        for team in json.loads((config.STATE / kept_count.SAME_WORK).read_text())["teams"]:
            counts, at = set(), {}
            for setting, value, sums in team["at"]:
                sums = {str(key): took for key, took in sums}
                merged, spent = sums["merged"], sums["['acme', 'pro']"]
                self.assertEqual((sums["landing"], sums["lines"], sums["unrated"]), (
                    3 * merged, runs[0]["first_review_lines"] * merged, 10 * spent))
                counts.add(sums["launches"])
                at.setdefault(setting, {})[value] = merged, sums["worked"], spent
            teams.append(((team["executor"] or team["orchestrator"])["name"], counts, at))
        return teams

    def test_a_launch_ends_where_ak_would_have_ended_it_at_each_value(self):
        one, two, three, four = ((0, 3 * rounds, 3 * rounds) for rounds in range(1, 5))
        merged, again, landed, stuck = (1, 15, 15), (1, 12, 12), (1, 11, 11), (0, 5, 5)
        for name, went, *cuts in (
                ("each round leaves one less", launch("fix-api", (4,), (3,), (2,), (1,), (0,)),
                 [merged], [one, two, merged], [three, four, merged], [one] * 4 + [merged] * 2),
                ("extra rounds from the first", launch("fix-api", (2,), (1,), (1,), (1,), (0,)),
                 [merged], [three, four, merged], [three, four, merged], [one] * 2 + [merged] * 4),
                ("a later round leaves more", launch("fix-api", (2,), (5,), (1,), (0,)), [again],
                 [two, two, again], [three, again, again], [one] * 2 + [two] * 3 + [again]),
                ("both landings were reviewed", launch("fix-api", (0, 3), (0, 2), (0,)), [landed],
                 [(0, 4, 4), landed, landed], [landed] * 3, [landed] * 6),
                ("an older rule let it go on", launch("fix-api", (6,), (0,)),
                 [one], [one] * 3, [one] * 3, [one] * 6),
                ("its checks failed after the review", launch("fix-api", (3,), checks=2),
                 [stuck], [one] + [stuck] * 2, [stuck] * 3, [one] * 3 + [stuck] * 3),
                ("it passed and never merged", launch("fix-api", (0,), **FAILED),
                 [one], [one] * 3, [one] * 3, [one] * 6)):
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
            launch("app-again", (0,), change="fix-app", executor="crux", executor_model="crux-1"),
            launch("fix-kit", (0,), executor="crux", executor_model="crux-1"),
            launch("own", (3,), (0,), kind="seat PR", own_orchestrator="nova"))
        self.assertEqual([team[:2] for team in teams], [("bolt", {2}), ("crux", {1})])
        self.assertEqual(own, ("nova", {1}, {"orchestrator_lines": {260: (1, 6, 6)}}))

    def test_launches_split_what_their_seat_spent_on_the_task_and_keep_it_when_cut(self):
        (_, _, at), own = self.counted(
            launch("fix-api", (3,), (3,), days=2), launch("again", (3,), (0,), change="fix-api"),
            launch("off", (0,), change="fix-api", limits=()),
            # past a round that passed ak gives an own change no extra one
            launch("own", (0, 2), (0,), limits=(300, 1, 2, 6), kind="seat PR",
                   own_orchestrator="nova", own_orchestrator_effort="high"),
            seats=({("nova", "high"): points(8)}, (), ()))
        self.assertEqual(at["review_rounds"], {1: (0, 6, 10), 2: (1, 12, 16), 3: (1, 12, 16)})
        self.assertEqual(own, ("nova", {1}, {"orchestrator_lines": {260: (0, 4, 8)}}))


if __name__ == "__main__":
    unittest.main()
