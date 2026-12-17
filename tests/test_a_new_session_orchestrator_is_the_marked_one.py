"""A new session's orchestrator is its marked default with `model_spent`'s own reason.  Offline."""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import orch, usage
from fixtures.sandbox import Sandbox


class DefaultOrchestrator(Sandbox):
    def setUp(self):
        super().setUp()
        self.now = 10000
        self.cfg = {
            "defaults": {"orchestrator": "lead", "workers": ["lead"]},
            "models": {name: {"harness": "claude", "model": f"{name}-1", "effort": "high",
                              "provider": f"p_{name}"} for name in ("lead", "anvil")},
            "providers": {f"p_{name}": {"mode": "subscription"} for name in ("lead", "anvil")},
        }

    def readings(self, lead_used, credits=None):
        meter = lambda used: [{"name": "weekly", "used": float(used), "pace": 0.0, "elapsed": 50.0,
                               "window_secs": 604800, "resets_at": self.now + 302400}]
        lead = {"resets": 0, "meters": meter(lead_used), **({"credits": credits} if credits else {})}
        providers = {"p_lead": lead, "p_anvil": {"resets": 0, "meters": meter(10)}}
        return usage._gate_flags(providers, self.now, self.cfg)

    def test_spent_default_stays_with_warn_naming_only_itself(self):
        model, why = orch.choose(self.cfg, self.readings(100))
        self.assertEqual(model, "lead")
        self.assertTrue(why.startswith("WARN lead:"), why)
        self.assertIn("launching lead anyway", why)
        self.assertNotIn("anvil", why)

    def test_fresh_and_credits_default_keep_model_spent_reason_without_warn(self):
        for providers in (self.readings(10), self.readings(100, credits=25)):
            model, why = orch.choose(self.cfg, providers)
            self.assertEqual((model, why), ("lead", usage.model_spent(self.cfg, "lead", providers)[1]))
            self.assertNotIn("WARN", why)
        self.assertIn("25 credits left", orch.choose(self.cfg, self.readings(100, credits=25))[1])


if __name__ == "__main__":
    unittest.main()
