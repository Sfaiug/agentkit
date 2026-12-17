"""Pure orchestrator pool membership toggles on defaults, seat, and Apply drafts.

Offline: synthetic configs and throwaway HOME kept catalogs with no live provider calls.
"""

import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, current_roles, usage
from agentkit.role_choices import FIELD, marked
from agentkit.role_draft import toggle, toggle_orchestrator

OFFERED = ("low", "medium", "high", "xhigh")
FORBIDDEN = (
    (config, "catalog"), (config, "catalog_held"), (config, "load"), (config, "save"),
    (config, "save_session"), (config, "update_session"), (config, "session_records"),
    (usage, "collect"), (usage, "held"),
)


def _cfg(*, extra_models=None, extra_providers=None):
    return {
        "providers": {**{f"p_{n}": {"mode": "subscription"} for n in ("astra", "fable", "opus")},
                      **(extra_providers or {})},
        "models": {
            "astra": {"harness": "echo", "model": "acme-a", "provider": "p_astra",
                      "effort": "high", "exec_effort": "medium", "review_effort": "low"},
            "fable": {"harness": "echo", "model": "acme-f", "provider": "p_fable",
                      "effort": "xhigh", "exec_effort": "low", "review_effort": "medium"},
            "opus": {"harness": "echo", "model": "acme-o", "provider": "p_opus",
                     "effort": "medium", "exec_effort": "high", "review_effort": "high"},
            **(extra_models or {}),
        },
        "defaults": {"orchestrator": "astra", "workers": ["astra", "fable"]},
    }


class ToggleOrchestratorPure(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        for mod, attr in FORBIDDEN:
            patch.object(mod, attr, side_effect=AssertionError(f"unexpected {attr}")).start()

    def test_add_to_two_effort_pool_remove_original_and_guard_last(self):
        cfg = _cfg()
        astra_levels, other_exec = ["high", "xhigh"], {"opus": ["low"]}
        base = {
            "orchestrator": "astra", "workers": ["astra", "fable"],
            "continue_with": {"orchestrator": ["opus"], "workers": ["opus"]},
            "custom": {"keep": [1, 2]},
            FIELD: {"orchestrator": {"astra": astra_levels}, "executor": other_exec},
        }
        cfg_snap, base_snap = copy.deepcopy(cfg), copy.deepcopy(base)

        both = toggle_orchestrator(cfg, base, "fable")
        self.assertEqual((marked(cfg, both, "orchestrator"), list(both[FIELD]["orchestrator"])),
                         ({"astra": ["high", "xhigh"], "fable": ["xhigh"]}, ["astra", "fable"]))
        self.assertIs(both[FIELD]["orchestrator"]["astra"], astra_levels)
        self.assertIs(both[FIELD]["executor"], other_exec)
        for key in ("workers", "continue_with", "custom"):
            self.assertIs(both[key], base[key])
        self.assertNotIn("reviewers", both)
        only_fable = toggle_orchestrator(cfg, both, "astra")
        self.assertEqual((marked(cfg, only_fable, "orchestrator"), only_fable["orchestrator"]),
                         ({"fable": ["xhigh"]}, "astra"))
        self.assertIs(only_fable[FIELD]["orchestrator"]["fable"], both[FIELD]["orchestrator"]["fable"])
        self.assertEqual(toggle_orchestrator(cfg, only_fable, "fable"), only_fable)
        self.assertEqual((cfg, base), (cfg_snap, base_snap))

    def test_legacy_seat_seeding_session_overrides_and_fallback_in_use(self):
        cfg = _cfg()
        legacy = {
            "orchestrator": "astra", "workers": ["astra", "fable"],
            "efforts": {"astra": {"effort": "low", "exec_effort": "high"},
                        "fable": {"effort": "medium", "exec_effort": "low", "review_effort": "high"}},
        }
        snap = copy.deepcopy(legacy)
        # Last effective orchestrator on a legacy record returns unchanged without role_choices.
        still = toggle_orchestrator(cfg, legacy, "astra")
        self.assertEqual(still, snap)
        self.assertNotIn(FIELD, still)

        pooled = toggle_orchestrator(cfg, legacy, "fable")
        self.assertEqual((marked(cfg, pooled, "orchestrator"), pooled["orchestrator"]),
                         ({"astra": ["low"], "fable": ["medium"]}, "astra"))
        self.assertNotIn("reviewers", pooled)
        self.assertIs(pooled["efforts"], legacy["efforts"])
        self.assertEqual((marked(cfg, pooled, "executor"), marked(cfg, pooled, "reviewer")),
                         ({"astra": ["high"], "fable": ["low"]}, {"astra": ["low"], "fable": ["high"]}))

        # Moved session with back_to and running fallback: neither field changes on edits.
        moved = {
            "orchestrator": "opus", "back_to": "astra", "workers": ["astra"],
            "continue_with": {"orchestrator": ["opus"]},
            "efforts": {"astra": {"effort": "high"}, "opus": {"effort": "low"},
                        "fable": {"effort": "medium"}},
        }
        moved_snap = copy.deepcopy(moved)
        self.assertEqual(toggle_orchestrator(cfg, moved, "astra"), moved_snap)
        m1 = toggle_orchestrator(cfg, moved, "fable")
        m2 = toggle_orchestrator(cfg, m1, "opus")
        m3 = toggle_orchestrator(cfg, m2, "astra")
        for rec, want in ((m1, {"astra": ["high"], "fable": ["medium"]}),
                          (m2, {"astra": ["high"], "fable": ["medium"], "opus": ["low"]}),
                          (m3, {"fable": ["medium"], "opus": ["low"]})):
            self.assertEqual((rec["orchestrator"], rec["back_to"]), ("opus", "astra"))
            self.assertEqual(marked(cfg, rec, "orchestrator"), want)
        self.assertIs(m3["continue_with"], moved["continue_with"])
        self.assertEqual((legacy, moved), (snap, moved_snap))

    def test_retired_name_order_preservation_and_last_choice_guard(self):
        cfg = _cfg()
        retired_levels, astra_levels, dormant_rev = ["high"], ["high", "xhigh"], {"opus": ["medium"]}
        rec = {
            "orchestrator": "astra", "workers": ["astra"], "reviewers": ["astra"],
            FIELD: {"orchestrator": {"retired": retired_levels, "astra": astra_levels},
                    "reviewer": dormant_rev},
        }
        snap = copy.deepcopy(rec)
        # Retired entry does not count as an effective orchestrator.
        self.assertEqual(toggle_orchestrator(cfg, rec, "astra"), snap)
        self.assertRaises(config.Error, toggle_orchestrator, cfg, rec, "retired")

        added = toggle_orchestrator(cfg, rec, "fable")
        self.assertEqual((list(added[FIELD]["orchestrator"]), marked(cfg, added, "orchestrator")),
                         (["retired", "astra", "fable"], {"astra": ["high", "xhigh"], "fable": ["xhigh"]}))
        self.assertIs(added[FIELD]["orchestrator"]["retired"], retired_levels)
        self.assertIs(added[FIELD]["orchestrator"]["astra"], astra_levels)
        self.assertIs(added[FIELD]["reviewer"], dormant_rev)

        dropped = toggle_orchestrator(cfg, added, "astra")
        self.assertEqual((list(dropped[FIELD]["orchestrator"]), marked(cfg, dropped, "orchestrator")),
                         (["retired", "fable"], {"fable": ["xhigh"]}))
        self.assertIs(dropped[FIELD]["orchestrator"]["retired"], retired_levels)
        self.assertIs(dropped[FIELD]["orchestrator"]["fable"], added[FIELD]["orchestrator"]["fable"])
        self.assertEqual(toggle_orchestrator(cfg, dropped, "fable"), dropped)

        # Pool holding only an unavailable name still seeds the effective legacy fallback.
        only_retired = {"orchestrator": "astra", "workers": ["astra"],
                        FIELD: {"orchestrator": {"retired": retired_levels}}}
        self.assertEqual(toggle_orchestrator(cfg, only_retired, "astra"), only_retired)
        seeded = toggle_orchestrator(cfg, only_retired, "fable")
        self.assertEqual((list(seeded[FIELD]["orchestrator"]), marked(cfg, seeded, "orchestrator")),
                         (["retired", "astra", "fable"], {"astra": ["high"], "fable": ["xhigh"]}))
        self.assertIs(seeded[FIELD]["orchestrator"]["retired"], retired_levels)
        self.assertEqual(rec, snap)

    def test_refusals_for_retired_unconfigured_missing_or_blank_scalar_and_bad_inputs(self):
        cfg = _cfg(extra_providers={"p_scalar": False}, extra_models={
            "ghost": {"harness": "echo", "model": "acme-g", "provider": "p_missing", "effort": "high"},
            "scalar_prov": {"harness": "echo", "model": "acme-s", "provider": "p_scalar", "effort": "high"},
            "no_harness": {"model": "acme-n", "provider": "p_astra", "effort": "high"},
            "no_effort": {"harness": "echo", "model": "acme-e", "provider": "p_astra"},
            "null_effort": {"harness": "echo", "model": "acme-u", "provider": "p_astra", "effort": None},
            "blank_effort": {"harness": "echo", "model": "acme-b", "provider": "p_astra", "effort": ""},
            "space_effort": {"harness": "echo", "model": "acme-w", "provider": "p_astra", "effort": "  "},
        })
        base = {"orchestrator": "astra", "workers": ["astra"]}
        for bad_model in ("missing", "ghost", "scalar_prov", "no_harness", "no_effort",
                          "null_effort", "blank_effort", "space_effort", None, ["fable"], 7):
            with self.subTest(model=bad_model):
                self.assertRaises(config.Error, toggle_orchestrator, cfg, base, bad_model)
        for bad_override in ({"effort": ""}, {"effort": " \t "}, {"exec_effort": "low"},
                             {"effort": 42}, {"effort": None}, {}, None):
            with self.subTest(override=bad_override):
                self.assertRaises(config.Error, toggle_orchestrator, cfg,
                                  {**base, "efforts": {"fable": bad_override}}, "fable")
        rescued = toggle_orchestrator(
            cfg, {**base, "efforts": {"blank_effort": {"effort": "low"}, "opus": None}},
            "blank_effort")
        self.assertEqual(marked(cfg, rescued, "orchestrator"),
                         {"astra": ["high"], "blank_effort": ["low"]})
        for bad_rec in ("not-a-dict", None, []):
            self.assertRaises(config.Error, toggle_orchestrator, cfg, bad_rec, "fable")


class ToggleOrchestratorIntegration(Sandbox):
    def test_current_role_changes_switches_fable_keeps_eligible_astra_and_preserves_other_roles(self):
        base = {"orchestrator": "astra", "workers": ["opus", "astra"]}
        both = toggle_orchestrator(
            self.cfg, toggle(self.cfg, base, "orchestrator", "astra", "high", OFFERED), "fable")
        draft = toggle_orchestrator(self.cfg, both, "fable")
        self.assertEqual(marked(self.cfg, both, "orchestrator"),
                         {"astra": ["xhigh", "high"], "fable": ["xhigh"]})
        self.assertEqual(marked(self.cfg, draft, "orchestrator"), {"astra": ["xhigh", "high"]})

        pool = dict(both[FIELD]["orchestrator"])
        astra_eff = {"astra": {"effort": "high", "exec_effort": "xhigh", "review_effort": "xhigh"}}
        fable_seat = config.new_session(self.cfg, "acme-fable", "fable", ["opus", "astra", "spark"],
                                        {"reviewers": ["opus", "astra"], FIELD: {"orchestrator": pool}})
        astra_seat = config.new_session(self.cfg, "acme-astra", "astra", ["opus", "astra", "spark"],
                                        {"reviewers": ["opus", "astra"], "efforts": copy.deepcopy(astra_eff),
                                         FIELD: {"orchestrator": pool}})
        astra_same = config.new_session(self.cfg, "acme-same", "astra", ["opus", "astra"],
                                        {"reviewers": ["opus", "astra"], "efforts": copy.deepcopy(astra_eff),
                                         FIELD: {"orchestrator": {"astra": ["xhigh", "high"]}}})

        roles = ("orchestrator", "executor", "reviewer")
        fable_chg, astra_chg, same_chg = (
            current_roles.changes(self.cfg, seat, both, draft, roles)
            for seat in (fable_seat, astra_seat, astra_same))
        self.assertEqual((fable_chg.roles, fable_chg.switch_orchestrator, fable_chg.preserve_reviewers),
                         ({"orchestrator": {"astra": ["xhigh", "high"]}}, True, None))
        self.assertEqual((astra_chg.roles, astra_chg.switch_orchestrator, astra_chg.preserve_reviewers),
                         ({"orchestrator": {"astra": ["xhigh", "high"]}}, False, None))
        self.assertEqual((bool(same_chg), same_chg.switch_orchestrator), (False, False))

    def test_save_boundary_round_trips_valid_pool_and_refuses_unlisted_scalar(self):
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError("live catalog")))
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"models": [
            {"id": "acme-a", "efforts": ["high", "xhigh"]},
            {"id": "acme-f", "efforts": ["high", "xhigh"]},
            {"id": "acme-o", "efforts": ["low", "high"]},  # opus scalar "medium" is unlisted
        ]}))
        config.save(_cfg())
        loaded = config.load()
        draft = toggle_orchestrator(
            loaded, toggle(loaded, loaded["defaults"], "orchestrator", "astra", "xhigh", OFFERED), "fable")
        config.save(loaded, draft)
        reopened = config.load()
        self.assertEqual(marked(reopened, reopened["defaults"], "orchestrator"),
                         {"astra": ["high", "xhigh"], "fable": ["xhigh"]})
        with patch.object(config, "catalog_held", side_effect=AssertionError("draft catalog read")):
            unlisted = toggle_orchestrator(reopened, reopened["defaults"], "opus")
        self.assertEqual(marked(reopened, unlisted, "orchestrator"),
                         {"astra": ["high", "xhigh"], "fable": ["xhigh"], "opus": ["medium"]})
        with self.assertRaisesRegex(config.Error, "unknown effort"):
            config.save(reopened, unlisted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
