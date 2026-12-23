"""A new session's orchestrator is one of those marked, with `model_spent`'s own reason.  Offline."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, menu, orch, role_choices, usage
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

    def readings(self, lead_used, credits=None, anvil_used=10):
        meter = lambda used: [{"name": "weekly", "used": float(used), "pace": 0.0, "elapsed": 50.0,
                               "window_secs": 604800, "resets_at": self.now + 302400}]
        lead = {"resets": 0, "meters": meter(lead_used), **({"credits": credits} if credits else {})}
        providers = {"p_lead": lead, "p_anvil": {"resets": 0, "meters": meter(anvil_used)}}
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

    def test_selected_pool(self):
        """Of several marks one is drawn; the older single name, marked no more, never is."""
        self.cfg["models"]["old"] = {**self.cfg["models"]["lead"], "model": "old-1"}
        self.cfg["models"]["anvil"]["harness"] = "codex"
        marks = {"lead": ["high"], "anvil": ["high", "max"]}
        self.cfg["defaults"].update({"orchestrator": "old", "continue_with": {"orchestrator": ["old"]},
                                     role_choices.FIELD: {"orchestrator": marks}})
        both = ["lead", "anvil"]
        for lead, anvil, present, drawn, warned in (
                (10, 10, ("claude", "codex"), both, False), (100, 10, ("claude", "codex"), ["anvil"], False),
                (100, 10, ("claude",), ["lead"], True), (100, 100, ("claude", "codex"), both, True),
                (10, 10, (), both, False)):
            with self.subTest(lead=lead, anvil=anvil, present=present), patch.object(
                    config, "harness_present", side_effect=lambda harness, *_a, **_kw: harness in present):
                pools = []
                model, why = orch.choose(self.cfg, self.readings(lead, anvil_used=anvil),
                                         pick=lambda pool: pools.append(pool) or pool[-1])
                self.assertEqual((pools, model, why.startswith(f"WARN {model}:")), ([drawn], drawn[-1], warned))
        del marks["lead"]
        with patch.object(config, "load", return_value=self.cfg), \
                patch.object(usage, "collect", return_value=self.readings(10)):
            self.assertEqual(menu.born([])["selected"]["orchestrator"], "anvil")

    def test_marked_effort(self):
        """It opens at one of its marked efforts, drawn once, and the next session has them all."""
        marks = {"anvil": ["high", "max"]}
        self.cfg["defaults"].update({"orchestrator": "anvil", role_choices.FIELD: {"orchestrator": marks}})
        self.assertEqual([role_choices.draw(self.cfg, self.cfg["defaults"], "orchestrator", name, pick=list)
                          for name in ("anvil", "lead")], [["high", "max"], None])
        config.save(self.cfg, self.cfg["defaults"])
        cfg = config.load()
        for drawn, others in (("high", {}), ("max", {"exec_effort": "high", "review_effort": "high"})):
            with self.subTest(drawn=drawn), patch.object(role_choices, "draw", return_value=drawn), \
                    patch.object(config, "harness_present", return_value=True), patch.object(orch, "launch"), \
                    patch.object(usage, "collect", return_value=self.readings(10)), \
                    patch.object(orch, "fresh_command", return_value=(["fake"], None)) as fresh:
                row = menu.born([])["selected"]
                self.assertEqual(config.model_at(cfg, row, "anvil", "orchestrator"), f"Anvil 1 {drawn}")
                orch.create(cfg, f"typed-{drawn}", self.root, prompting=False)
                orch.ensure(cfg, f"ticked-{drawn}", log=lambda _line: None)
                self.assertEqual([call.args[0]["models"]["anvil"]["effort"]
                                  for call in fresh.call_args_list], [drawn] * 2)
                for name in (f"typed-{drawn}", f"ticked-{drawn}"):
                    record = config.load_session(cfg, name)
                    self.assertEqual(record["efforts"]["anvil"], {"effort": drawn, **others})
                    # the pair it runs alone: its page marks no other, whatever new seats may draw
                    self.assertEqual(role_choices.marked(cfg, record, "orchestrator"), {"anvil": [drawn]})
        self.assertEqual(config.load()["defaults"][role_choices.FIELD], {"orchestrator": marks})

    def test_marked_effort_of_another_picked_on_the_row(self):
        """Its first pick draws one, its builds left alone; a step by hand outlasts the next pick."""
        self.cfg["defaults"].update({"workers": ["anvil"], role_choices.FIELD: {
            "orchestrator": {"lead": ["high"], "anvil": ["max"]}}})
        with patch.object(config, "load", return_value=self.cfg), \
                patch.object(config, "harness_present", return_value=True), \
                patch.object(orch, "choose", return_value=("lead", "")), \
                patch.object(usage, "collect", return_value=self.readings(10)):
            row = menu.born([])["selected"]
            for picked, held, efforts in (
                    ("anvil", {("anvil", "exec_effort"): ("high", "low")},
                     {"effort": "max", "exec_effort": "low", "review_effort": "high"}),
                    ("lead", {("anvil", "effort"): ("max", "medium")},
                     {"effort": "medium", "exec_effort": "low", "review_effort": "high"}),
                    ("anvil", {}, {"effort": "medium", "exec_effort": "low", "review_effort": "high"})):
                with self.subTest(picked=picked, held=held):
                    self.assertEqual(menu.flip_mark(self.cfg, None, row, held, picked, 0, {}, None, born=True), "")
                    self.assertEqual((row["orchestrator"], row["efforts"]["anvil"]), (picked, efforts))


if __name__ == "__main__":
    unittest.main()
