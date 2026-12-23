"""Your runs and ak models open on the same efforts, counted once in each role."""

import copy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, ledger, matrix, menu, own, terminal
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

    def test_either_marked_orchestrator_keeps_the_page_mark_alone_across_refreshes(self):
        before = copy.deepcopy(self.cfg)
        keys = iter(terminal.Key(key) if key else None
                    for key in ("down", "space", None, "up", "space", None, "esc"))
        hub = SimpleNamespace(fd=None, drain=lambda: True)
        count = (None, None, {"month": {}, "currency": "USD"}, self.tasks(), {})

        def read(*args, **kwargs):
            return next(keys)

        with patch.dict(os.environ, {"COLUMNS": "160", "LINES": "40"}), \
                patch.object(menu, "runs_mark", return_value=()), \
                patch.object(menu, "_reread", return_value=self.cfg), \
                patch.object(menu, "waited", return_value=count), patch.object(menu, "blink"), \
                patch.object(menu, "moving", read), patch.object(terminal, "read_key", read), \
                patch.object(terminal, "on_screen", return_value=[]), \
                patch.object(terminal, "frame", return_value={}) as frame, \
                patch.object(own, "by_role", wraps=own.by_role) as reports:
            menu._your_runs(self.cfg, None, self.record, {}, None, hub, None, None)

        def clickable(draw):
            return [cells[0][1] for (role, _), cells, line in draw.kwargs["places"].values()
                    if role == "orchestrator" and line == 0]

        self.assertEqual([[one[-1] for one in call.args[1]["orchestrator"]]
                          for call in reports.call_args_list],
                         [["high", "xhigh"], ["xhigh"], ["xhigh"], ["high"], ["high"]])
        self.assertEqual(clickable(frame.call_args_list[0]), [1, 1])
        self.assertEqual(clickable(frame.call_args), [0, 1])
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

    def test_removed_main_leaves_the_running_seats_own_effort(self):
        seat = {"orchestrator": "acme", "back_to": "gale", "workers": ["acme"],
                "efforts": {"acme": {"effort": "xhigh", "review_effort": "high"}}}
        self.home.write(".agentkit/state/session-fix-api.json", seat)
        self.assertEqual(menu.team_over(self.cfg, seat)[1]["orchestrator"],
                         {("codex", "acme-1", None, "xhigh"): True})
        self.assertEqual(seat["back_to"], "gale")
        done = self.home.ak("models", "--json", env={**ENV, "AGENTKIT_SESSION": "fix-api"})
        self.assertEqual(done.code, 0, done.err)
        used = [row for row in json.loads(done.out)["own"]["orchestrator"] if row["in_use"]]
        self.assertEqual([(r["model"], r["effort"], r["tasks"]) for r in used], [("acme-1", "xhigh", 1)])

    def test_blank_reviewer_leaves_both_builder_efforts_unconstrained_in_every_view(self):
        seat = {"orchestrator": "acme", "workers": ["acme"],
                "efforts": {"acme": {"effort": "high", "review_effort": ""}},
                "role_choices": {"executor": {"acme": ["high", "xhigh"]}}}
        now, opened = menu.team_over(self.cfg, seat)
        page = own.by_role(self.tasks(), opened, {}, self.cfg, now)
        self.assertEqual(rows(page, "executor"), [("high", True, 2, 1), ("xhigh", True, 1, 0)])
        self.home.write(".agentkit/state/session-fix-api.json", seat)
        env = {**ENV, "AGENTKIT_SESSION": "fix-api", "COLUMNS": "120"}
        text = self.home.ak("models", env=env)
        self.assertEqual(text.code, 0, text.err)
        self.assertEqual(text.out.splitlines()[0], "Your team now: 3 tasks")
        done = self.home.ak("models", "--json", env=env)
        self.assertEqual(done.code, 0, done.err)
        report = json.loads(done.out)["own"]
        self.assertEqual(rows(report, "executor")[:2], rows(page, "executor"))
        self.assertEqual(report["team"]["tasks"], 3)
        self.assertIn((None, False, 0, 0), rows(report, "reviewer"))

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
        self.assertEqual(levels(seat), {"orchestrator": ["high"], "executor": ["high", "xhigh"],
                                       "reviewer": ["xhigh"]})
        seat["efforts"]["acme"]["review_effort"] = ""
        self.assertEqual(matrix.team_now(self.cfg, seat)["reviewer"],
                         {("codex", "acme-1", None, None): False})
        self.assertEqual(levels(seat)["reviewer"], [])


if __name__ == "__main__":
    unittest.main()
