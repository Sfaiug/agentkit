"""Your runs and ak models open on the same efforts, counted once in each role."""

import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, ledger, matrix, menu, own
from fixtures import akconfig, fakeadapter
from fixtures.akbin import Home
from fixtures.akscreen import ENV
from test_key_models_json_counts_tasks_by_team import FAILED, NOW, history, run


def rows(report, role):
    return [(row["effort"], row["in_use"], row["tasks"], row["live"]) for row in report[role]]


class MarkedEffortRows(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(Home())
        fakeadapter.install(self.home, codex="pass")
        akconfig.write(self.home, {
            "acme": {"harness": "codex", "model": "acme-1", "label": "Acme", "effort": "low",
                     "exec_effort": "medium", "review_effort": "max"},
            "bolt": "codex"}, orchestrator="bolt", workers=["acme"], extra="""
[defaults.role_choices]
orchestrator = { acme = ["high", "xhigh"] }
executor = { acme = ["high", "xhigh"] }
reviewer = { acme = ["high"] }
""")
        self.cfg = akconfig.read(self.home)
        self.record = self.cfg["defaults"]

        def task(name, effort, executor="acme", **fields):
            return run(name, 1, orchestrator="acme", executor=executor, executor_effort=effort,
                       reviewer="acme", **fields)

        runs = [task("fix-api", "high"),
                task("fix-docs", "xhigh", orchestrator_effort="xhigh", **FAILED),
                task("fix-cache", "high", **FAILED), task("fix-log", "low"),
                task("fix-mail", None, **FAILED), task("fix-old", "high", executor="gale")]
        reviews = [(r["run_id"], 1, "xhigh" if r["run_id"] == "fix-cache" else "high") for r in runs]
        history(self.home, runs, reviews)

    def tasks(self):
        with patch.object(config, "HOME", self.home.path / ".agentkit"):
            return ledger.counted(until=NOW, with_own=True)[1]

    def test_opening_and_diving_into_one_effort_leave_the_saved_team_alone(self):
        teams = self.tasks()
        before = copy.deepcopy(self.cfg)
        now, opened = menu.team_over(self.cfg, self.record)
        high, xhigh = [("codex", "acme-1", None, word) for word in ("high", "xhigh")]
        self.assertEqual(opened, {"orchestrator": {high: True, xhigh: True},
                                  "executor": {high: True, xhigh: True}, "reviewer": {high: True}})
        self.assertEqual(now, opened)

        def count(marks, tasks, merged):
            report = own.by_role(teams, marks, {}, self.cfg, now)
            self.assertEqual((report["team"]["tasks"], report["team"]["live"]), (tasks, merged))
            self.assertEqual(rows(report, "reviewer"), [("high", True, tasks, merged)])
            return report

        both = count(opened, 2, 1)
        self.assertEqual(rows(both, "orchestrator"), [("high", True, 1, 1), ("xhigh", True, 1, 0)])
        self.assertEqual(rows(both, "executor"), [("high", True, 1, 1), ("xhigh", True, 1, 0)])
        one = own.flip(opened, "executor", both["executor"][1])
        just_high = count(one, 1, 1)
        self.assertEqual(rows(just_high, "executor"), [("high", True, 1, 1), ("xhigh", False, 1, 0)])
        self.assertEqual(rows(just_high, "orchestrator"), [("high", True, 1, 1), ("xhigh", True, 0, 0)])
        neither = own.flip(one, "executor", just_high["executor"][0])
        unfiltered = count(neither, 5, 3)
        self.assertEqual(rows(unfiltered, "executor"), [("high", False, 1, 1), ("xhigh", False, 1, 0)])
        self.assertEqual(rows(unfiltered, "orchestrator"), [("high", True, 4, 3), ("xhigh", True, 1, 0)])
        self.assertEqual(menu.team_over(self.cfg, self.record), (now, opened))
        self.assertEqual(self.cfg, before)

    def test_models_and_json(self):
        done = self.home.ak("models", env={**ENV, "COLUMNS": "120"})
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual([" ".join(line.split()) for line in done.out.splitlines() if "Acme " in line],
                         ["● Acme high 1", "● Acme xhigh 1",
                          "■ Acme high 1", "■ Acme xhigh 1", "■ Acme high 2"])
        done = self.home.ak("models", "--json", env=ENV)
        self.assertEqual(done.code, 0, done.err)
        report = json.loads(done.out)["own"]
        self.assertEqual(report["team"]["tasks"], 2)
        self.assertEqual(rows(report, "orchestrator"), [("high", True, 1, 1), ("xhigh", True, 1, 0)])
        self.assertEqual(rows(report, "reviewer"), [("high", True, 2, 1), ("xhigh", False, 1, 0)])
        self.assertEqual(rows(report, "executor"), [
            ("high", True, 1, 1), ("xhigh", True, 1, 0), ("low", False, 1, 1),
            (None, False, 1, 0), ("high", False, 1, 1)])
        self.assertEqual(report["executor"][-1]["model"], "gale")

    def test_empty_roles_ignore_stale_choices_and_do_not_filter(self):
        teams = self.tasks()
        for field, role, tasks in (("workers", "executor", 5), ("reviewers", "reviewer", 3)):
            seat = {**self.record, "reviewers": ["acme"], field: []}
            now, opened = menu.team_over(self.cfg, seat)
            self.assertEqual(now[role], {})
            self.assertEqual(own.by_role(teams, opened, {}, self.cfg, now)["team"]["tasks"], tasks)
            self.assertEqual(own.by_role(teams, now, {}, self.cfg)["team"]["tasks"], tasks)

    def test_implicit_reviewers_follow_names_and_keep_their_own_scalar_effort(self):
        seat = {"orchestrator": "acme", "workers": ["acme"]}

        def levels(record):
            return {role: [one[-1] for one in marks]
                    for role, marks in menu.team_over(self.cfg, record)[1].items()}

        self.assertEqual(levels(seat), {"orchestrator": ["low"], "executor": ["medium"],
                                       "reviewer": ["max"]})
        seat["efforts"] = {"acme": {"effort": "high", "review_effort": "xhigh"}}
        self.assertEqual(levels(seat), {"orchestrator": ["high"], "executor": ["high"],
                                       "reviewer": ["xhigh"]})
        seat["role_choices"] = {"executor": {"acme": ["xhigh", "high", "xhigh"]}}
        self.assertEqual(levels(seat), {"orchestrator": ["high"], "executor": ["xhigh", "high"],
                                       "reviewer": ["xhigh"]})
        seat["efforts"]["acme"]["review_effort"] = ""
        self.assertEqual(matrix.team_now(self.cfg, seat)["reviewer"],
                         {("codex", "acme-1", None, None): False})
        self.assertEqual(levels(seat)["reviewer"], [])


if __name__ == "__main__":
    unittest.main()
