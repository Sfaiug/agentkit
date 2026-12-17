"""A new session takes every marked builder and reviewer from `[defaults]` as they are:
`menu.born` keeps spent and uninstalled marks, keeps the orchestrator `orch.choose` gave,
keeps empty `reviewers` empty, and copies lists so editing leaves the loaded config alone. Offline.
"""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, orch, usage
from fixtures.sandbox import Sandbox

HARNESSES = {"lead": "lead_h", "bolt": "bolt_h", "crux": "crux_h", "anvil": "anvil_h"}
ALL = set(HARNESSES.values())
BOTH = {"orchestrator": "lead", "workers": ["bolt", "crux"], "reviewers": ["bolt", "crux"]}


class NewSessionTakesEveryMark(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg = {
            "models": {n: {"harness": h, "model": f"{n}-1", "effort": "high", "provider": f"p_{n}"}
                       for n, h in HARNESSES.items()},
            "providers": {f"p_{n}": {"mode": "subscription"} for n in HARNESSES},
        }
        self.stack.enter_context(patch.object(orch, "held_names", set))

    def open_row(self, used=(), present=ALL, *, workers=("bolt", "crux"), reviewers=None):
        defaults = {"orchestrator": "lead", "workers": list(workers),
                    **({"reviewers": list(reviewers)} if reviewers is not None else {})}
        cfg = {**self.cfg, "defaults": defaults}
        readings = usage.Readings({
            f"p_{name}": {"meters": [{"name": "weekly", "used": 100 if name in used else 10,
                                     "exhausted": name in used}]}
            for name in HARNESSES
        })
        readings.harnesses = {h: f"{h} is not installed" for h in ALL - present}
        with patch.object(config, "load", return_value=cfg), \
                patch.object(usage, "collect", return_value=readings), \
                patch.object(config, "harness_present", side_effect=lambda h, *_a, **_kw: h in present):
            return menu.born([])

    def test_spent_marks_and_orchestrator_stay_on_the_born_row(self):
        for used, workers, reviewers, expected in (
                (("bolt",), ("bolt", "crux"), None, BOTH),
                (("bolt",), ("bolt", "crux"), ("bolt", "crux"), BOTH),
                (("lead",), ("bolt", "crux"), ("bolt", "crux"), BOTH),
                (("bolt",), ("bolt",), ("crux",),
                 {"orchestrator": "lead", "workers": ["bolt"], "reviewers": ["crux"]})):
            with self.subTest(used=used, workers=workers, reviewers=reviewers):
                self.assertEqual(self.open_row(used, workers=workers, reviewers=reviewers)["selected"], expected)

    def test_uninstalled_marks_and_orchestrator_stay_without_unmarked_models(self):
        for present, used, refused in (({"lead_h", "crux_h", "anvil_h"}, (), False),
                                       ({"bolt_h", "crux_h", "anvil_h"}, ("bolt",), False),
                                       ({"lead_h", "anvil_h"}, (), True),
                                       (set(), ("bolt",), True)):
            with self.subTest(present=sorted(present), used=used):
                row = self.open_row(used, present)
                self.assertEqual(row["selected"], BOTH)
                self.assertEqual(bool(menu.born_refusal(row)), refused)

    def test_empty_reviewers_stays_empty_and_editing_the_row_leaves_config_alone(self):
        self.assertEqual(self.open_row(reviewers=())["selected"]["reviewers"], [])
        for reviewers in (None, ["crux"]):
            row = self.open_row(reviewers=reviewers)
            before = copy.deepcopy(row["cfg"]["defaults"])
            self.assertIsNot(row["selected"]["workers"], row["selected"]["reviewers"])
            row["selected"]["workers"].append("anvil")
            row["selected"]["reviewers"].clear()
            self.assertEqual(row["cfg"]["defaults"], before)


if __name__ == "__main__":
    unittest.main()
