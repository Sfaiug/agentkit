"""Pure single-effort toggles on defaults, seat, and Apply drafts.

Offline: synthetic configs and throwaway HOME kept catalogs with no live provider calls.
"""

import copy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config
from agentkit.role_choices import FIELD, marked
from agentkit.role_draft import toggle_effort

OFFERED = ("low", "medium", "high", "xhigh")


def _cfg(*, acme_effort="medium", exec_effort="high", review_effort="low"):
    return {
        "providers": {f"p_{n}": {"mode": "subscription"} for n in ("acme", "bolt", "crux")},
        "models": {
            "acme": {"harness": "echo", "model": "acme-a", "provider": "p_acme",
                     "effort": acme_effort, "exec_effort": exec_effort, "review_effort": review_effort},
            "bolt": {"harness": "echo", "model": "acme-b", "provider": "p_bolt",
                     "effort": "low", "exec_effort": "medium", "review_effort": "high"},
            "crux": {"harness": "echo", "model": "acme-c", "provider": "p_crux",
                     "effort": "high", "exec_effort": "low", "review_effort": "medium"},
        },
        "defaults": {"orchestrator": "acme", "workers": ["acme", "bolt"], "reviewers": ["acme", "bolt"]},
    }


class ToggleEffortPure(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        for attr in ("catalog", "catalog_held", "load", "save", "session_records"):
            patch.object(config, attr, side_effect=AssertionError(f"unexpected {attr}")).start()

    def test_scalar_fallback_repeated_edits_order_and_last_tick_in_all_roles(self):
        cfg = _cfg()
        for role, start in (("orchestrator", "medium"), ("executor", "high"), ("reviewer", "low")):
            with self.subTest(role=role):
                base = {"orchestrator": "acme", "workers": ["acme", "bolt"], "reviewers": ["acme", "bolt"],
                        "efforts": {"acme": {"effort": "medium", "exec_effort": "high", "review_effort": "low"}},
                        "custom": {"keep": [1, 2]}}
                snap = copy.deepcopy(base)
                # Last tick on a legacy record leaves it unchanged without creating role_choices.
                still = toggle_effort(cfg, base, role, "acme", start, OFFERED)
                self.assertEqual(still, snap)
                self.assertNotIn(FIELD, still)
                # Add xhigh, then a third level, remove the original, clear back to one, then re-add.
                r1 = toggle_effort(cfg, base, role, "acme", "xhigh", OFFERED)
                self.assertEqual(marked(cfg, r1, role)["acme"], [start, "xhigh"])
                other_level = "low" if start != "low" else "high"
                r2 = toggle_effort(cfg, r1, role, "acme", other_level, OFFERED)
                self.assertEqual(marked(cfg, r2, role)["acme"], [start, "xhigh", other_level])
                r3 = toggle_effort(cfg, r2, role, "acme", start, OFFERED)
                self.assertEqual(marked(cfg, r3, role)["acme"], ["xhigh", other_level])
                r4 = toggle_effort(cfg, r3, role, "acme", other_level, OFFERED)
                self.assertEqual(marked(cfg, r4, role)["acme"], ["xhigh"])
                r5 = toggle_effort(cfg, r4, role, "acme", "xhigh", OFFERED)
                self.assertEqual(r5, r4)
                self.assertEqual(marked(cfg, r5, role)["acme"], ["xhigh"])
                r6 = toggle_effort(cfg, r5, role, "acme", start, OFFERED)
                self.assertEqual(marked(cfg, r6, role)["acme"], ["xhigh", start])
                self.assertEqual(base, snap)
                self.assertIs(r6["efforts"], base["efforts"])
                self.assertIs(r6["custom"], base["custom"])
                if role == "orchestrator":
                    self.assertEqual(r1["orchestrator"], "acme")
                    self.assertEqual(r1[FIELD]["orchestrator"], {"acme": [start, "xhigh"]})

    def test_orchestrator_pool_with_running_model_outside_pool_and_back_to(self):
        cfg = _cfg()
        # Legacy single orchestrator with back_to creates pool for back_to while keeping running model.
        legacy = {"orchestrator": "bolt", "back_to": "acme", "workers": ["acme"]}
        with self.assertRaises(config.Error):
            toggle_effort(cfg, legacy, "orchestrator", "bolt", "high", OFFERED)
        pooled = toggle_effort(cfg, legacy, "orchestrator", "acme", "xhigh", OFFERED)
        self.assertEqual((pooled["orchestrator"], pooled["back_to"]), ("bolt", "acme"))
        self.assertEqual(marked(cfg, pooled, "orchestrator"), {"acme": ["medium", "xhigh"]})

        # Explicit two-model pool with concrete running orchestrator outside the pool.
        seat = {
            "orchestrator": "acme", "back_to": "acme", "workers": ["acme"],
            "continue_with": {"orchestrator": ["acme"], "workers": ["crux"]},
            "efforts": {"acme": {"effort": "high"}},
            FIELD: {"orchestrator": {"bolt": ["low"], "crux": ["medium", "high"]}},
        }
        snap = copy.deepcopy(seat)
        with self.assertRaises(config.Error):
            toggle_effort(cfg, seat, "orchestrator", "acme", "high", OFFERED)
        r1 = toggle_effort(cfg, seat, "orchestrator", "bolt", "high", OFFERED)
        self.assertEqual(marked(cfg, r1, "orchestrator"), {"bolt": ["low", "high"], "crux": ["medium", "high"]})
        self.assertIs(r1[FIELD]["orchestrator"]["crux"], seat[FIELD]["orchestrator"]["crux"])
        r2 = toggle_effort(cfg, r1, "orchestrator", "crux", "medium", OFFERED)
        self.assertEqual(marked(cfg, r2, "orchestrator"), {"bolt": ["low", "high"], "crux": ["high"]})
        self.assertEqual((r2["orchestrator"], r2["back_to"]), ("acme", "acme"))
        self.assertIs(r2["continue_with"], seat["continue_with"])
        self.assertIs(r2["efforts"], seat["efforts"])
        self.assertEqual(seat, snap)

    def test_held_levels_after_catalog_change_and_legacy_blank_scalar(self):
        cfg = _cfg()
        narrowed = ("low", "medium", "high")
        rec = {"orchestrator": "acme", "workers": ["acme"],
               FIELD: {"executor": {"acme": ["high", "legacy"]}}}
        # Adding an offered level preserves the unoffered held level in order.
        added = toggle_effort(cfg, rec, "executor", "acme", "medium", narrowed)
        self.assertEqual(marked(cfg, added, "executor")["acme"], ["high", "legacy", "medium"])
        # Removing the offered level keeps the held unoffered level; last tick leaves it unchanged.
        only_held = toggle_effort(cfg, rec, "executor", "acme", "high", narrowed)
        self.assertEqual(marked(cfg, only_held, "executor")["acme"], ["legacy"])
        self.assertEqual(toggle_effort(cfg, only_held, "executor", "acme", "legacy", narrowed), only_held)
        # Removing a held unoffered level is allowed, and re-adding it is refused.
        cleared = toggle_effort(cfg, rec, "executor", "acme", "legacy", narrowed)
        self.assertEqual(marked(cfg, cleared, "executor")["acme"], ["high"])
        with self.assertRaises(config.Error):
            toggle_effort(cfg, cleared, "executor", "acme", "legacy", narrowed)
        # Held legacy blank scalar stays beside a newly added level, can be cleared, never re-added.
        blank_cfg = _cfg(exec_effort="")
        blank_rec = {"orchestrator": "acme", "workers": ["acme"]}
        self.assertEqual(toggle_effort(blank_cfg, blank_rec, "executor", "acme", "", narrowed), blank_rec)
        with_high = toggle_effort(blank_cfg, blank_rec, "executor", "acme", "high", narrowed)
        self.assertEqual(marked(blank_cfg, with_high, "executor")["acme"], ["", "high"])
        clean = toggle_effort(blank_cfg, with_high, "executor", "acme", "", narrowed)
        self.assertEqual(marked(blank_cfg, clean, "executor")["acme"], ["high"])
        for bad_word in ("", " ", "\t"):
            with self.assertRaises(config.Error):
                toggle_effort(blank_cfg, clean, "executor", "acme", bad_word, ("", " ", "high"))

    def test_implicit_and_empty_reviews_dormant_data_and_refusals(self):
        cfg = _cfg()
        dormant_exec = ["high"]
        dormant_rev = {"crux": ["medium"]}
        rec = {
            "orchestrator": "acme", "workers": ["acme", "bolt"],
            "continue_with": {"orchestrator": ["bolt"], "workers": ["crux"], "reviewers": ["crux"]},
            FIELD: {"executor": {"crux": dormant_exec}, "reviewer": dormant_rev},
        }
        snap = copy.deepcopy(rec)
        # Builder edit leaves implicit reviewers omitted, reviewer marks unchanged, and dormant data intact.
        exec_ed = toggle_effort(cfg, rec, "executor", "acme", "xhigh", OFFERED)
        self.assertNotIn("reviewers", exec_ed)
        self.assertEqual(marked(cfg, exec_ed, "executor"), {"acme": ["high", "xhigh"], "bolt": ["medium"]})
        self.assertEqual(marked(cfg, exec_ed, "reviewer"), {"acme": ["low"], "bolt": ["high"]})
        self.assertIs(exec_ed[FIELD]["executor"]["crux"], dormant_exec)
        self.assertIs(exec_ed[FIELD]["reviewer"], dormant_rev)
        # Reviewer edit on implicit reviewers leaves executor marks and omitted reviewers intact.
        rev_ed = toggle_effort(cfg, exec_ed, "reviewer", "acme", "xhigh", OFFERED)
        self.assertNotIn("reviewers", rev_ed)
        self.assertEqual(marked(cfg, rev_ed, "reviewer"), {"acme": ["low", "xhigh"], "bolt": ["high"]})
        self.assertEqual(marked(cfg, rev_ed, "executor"), {"acme": ["high", "xhigh"], "bolt": ["medium"]})
        self.assertEqual(rev_ed[FIELD]["reviewer"]["crux"], ["medium"])
        self.assertEqual(rec, snap)
        # Explicit empty reviewers refuse any reviewer edit while builder edits keep reviewers empty.
        no_rev = {**rec, "reviewers": []}
        with self.assertRaises(config.Error):
            toggle_effort(cfg, no_rev, "reviewer", "acme", "high", OFFERED)
        kept_empty = toggle_effort(cfg, no_rev, "executor", "acme", "xhigh", OFFERED)
        self.assertEqual(kept_empty["reviewers"], [])
        self.assertEqual(marked(cfg, kept_empty, "reviewer"), {})
        # Refusals: fallback-only, dormant, unknown/unoffered model, unknown role, bad inputs.
        unoffered_cfg = {**cfg, "models": {**cfg["models"], "ghost": {
            "harness": "echo", "model": "acme-g", "provider": "p_missing", "effort": "high"}}}
        with self.assertRaises(config.Error):
            toggle_effort(unoffered_cfg, {**rec, "workers": ["acme", "ghost"]},
                          "executor", "ghost", "xhigh", OFFERED)
        for args in (
            (rec, "orchestrator", "bolt", "high", OFFERED),       # fallback only
            (rec, "executor", "crux", "high", OFFERED),           # fallback & dormant only
            (rec, "reviewer", "crux", "high", OFFERED),           # fallback & dormant only
            (rec, "executor", "missing", "high", OFFERED),        # unknown model
            (rec, "fixer", "acme", "high", OFFERED),              # unknown role
            (rec, "executor", "acme", "turbo", OFFERED),          # unavailable effort
            (rec, "executor", "acme", "", OFFERED),               # blank effort
            (rec, "executor", "acme", "   ", OFFERED),            # whitespace effort
            (rec, "executor", "acme", None, OFFERED),             # non-string effort
            (rec, "executor", ["acme"], "xhigh", OFFERED),        # non-string model
            (rec, "executor", "acme", "h", "high"),               # string passed as offered
            (rec, "executor", "acme", "xhigh", None),             # non-iterable offered
            ("not-a-dict", "executor", "acme", "xhigh", OFFERED),
        ):
            with self.subTest(args=args[1:]):
                with self.assertRaises(config.Error):
                    toggle_effort(cfg, *args)


class ToggleEffortSaveReopen(Sandbox):
    def test_save_and_reopen_proposed_defaults_at_two_efforts_in_all_three_roles(self):
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError("live catalog")))
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"models": [
            {"id": f"acme-{k}", "efforts": list(OFFERED)} for k in ("a", "b", "c")]}))
        config.save(_cfg())
        loaded = config.load()
        draft = loaded["defaults"]
        draft = toggle_effort(loaded, draft, "orchestrator", "acme", "high", OFFERED)
        self.assertEqual(marked(loaded, draft, "orchestrator"), {"acme": ["medium", "high"]})
        draft = toggle_effort(loaded, draft, "executor", "acme", "xhigh", OFFERED)
        self.assertEqual(marked(loaded, draft, "executor"), {"acme": ["high", "xhigh"], "bolt": ["medium"]})
        draft = toggle_effort(loaded, draft, "reviewer", "acme", "high", OFFERED)
        self.assertEqual(marked(loaded, draft, "reviewer"), {"acme": ["low", "high"], "bolt": ["high"]})
        config.save(loaded, draft)
        reopened = config.load()
        self.assertEqual(marked(reopened, reopened["defaults"], "orchestrator"), {"acme": ["medium", "high"]})
        self.assertEqual(marked(reopened, reopened["defaults"], "executor"),
                         {"acme": ["high", "xhigh"], "bolt": ["medium"]})
        self.assertEqual(marked(reopened, reopened["defaults"], "reviewer"),
                         {"acme": ["low", "high"], "bolt": ["high"]})


if __name__ == "__main__":
    unittest.main()
