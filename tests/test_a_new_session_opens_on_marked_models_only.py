"""A new session's crew is its marked models and the orchestrator it was handed: `default_crew`
never swaps the orchestrator and never brings an unmarked model into builders or reviewers.
Offline.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, orch, usage, versions
from fixtures.sandbox import Sandbox

HARNESSES = {"lead": "lead_h", "bolt": "mark_h", "crux": "mark_h", "anvil": "anvil_h"}
ALL_HARNESSES = set(HARNESSES.values())


class MarkedModelsOnly(Sandbox):
    def setUp(self):
        super().setUp()
        self.now = 10000
        self.cfg = {
            "defaults": {"orchestrator": "lead", "workers": ["bolt", "crux"],
                         "reviewers": ["bolt", "crux"]},
            "models": {
                name: {"harness": harness, "model": f"{name}-1", "effort": "high",
                       "provider": f"p_{name}"}
                for name, harness in HARNESSES.items()
            },
            "providers": {f"p_{name}": {"mode": "subscription"} for name in HARNESSES},
        }

    def readings(self, used):
        providers = {
            f"p_{name}": {"resets": 0, "meters": [{"name": "weekly", "used": float(used.get(name, 10)),
                                                   "pace": 0.0, "elapsed": 50.0,
                                                   "window_secs": 604800,
                                                   "resets_at": self.now + 302400}]}
            for name in HARNESSES
        }
        return usage._gate_flags(providers, self.now, self.cfg)

    def crew(self, used=(), present=ALL_HARNESSES, *, workers=None, reviewers=None):
        cfg = {**self.cfg, "defaults": {
            "orchestrator": "lead",
            "workers": self.cfg["defaults"]["workers"] if workers is None else workers,
            "reviewers": self.cfg["defaults"]["reviewers"] if reviewers is None else reviewers,
        }}
        with patch.object(versions, "live", wraps=versions.live) as live, \
                patch.object(config, "harness_present", side_effect=lambda h, *_a, **_kw: h in present):
            result = orch.default_crew(cfg, self.readings(dict.fromkeys(used, 100)), "lead")
        live.assert_called_once()
        return result

    def test_spent_mark_stays_when_group_has_none_left(self):
        self.assertEqual(self.crew(["bolt"], workers=["bolt"], reviewers=["crux"]),
                         {"orchestrator": "lead", "workers": ["bolt"], "reviewers": ["crux"]})

    def test_spent_mark_is_dropped_while_another_mark_is_left(self):
        self.assertEqual(self.crew(["bolt"]),
                         {"orchestrator": "lead", "workers": ["crux"], "reviewers": ["crux"]})

    def test_no_harness_installed_keeps_all_marks_even_when_one_is_spent(self):
        self.assertEqual(self.crew(["bolt"], present=set()),
                         {"orchestrator": "lead", "workers": ["bolt", "crux"],
                          "reviewers": ["bolt", "crux"]})

    def test_marks_harness_installed_without_orchestrator_drops_spent_mark(self):
        self.assertEqual(self.crew(["bolt"], present={"mark_h", "anvil_h"}),
                         {"orchestrator": "lead", "workers": ["crux"], "reviewers": ["crux"]})

    def test_orchestrator_harness_installed_without_marks_keeps_all_marks(self):
        self.assertEqual(self.crew(present={"lead_h", "anvil_h"}),
                         {"orchestrator": "lead", "workers": ["bolt", "crux"],
                          "reviewers": ["bolt", "crux"]})

    def test_spent_orchestrator_is_kept_as_handed_in(self):
        self.assertEqual(self.crew(["lead"]),
                         {"orchestrator": "lead", "workers": ["bolt", "crux"],
                          "reviewers": ["bolt", "crux"]})


if __name__ == "__main__":
    unittest.main()
