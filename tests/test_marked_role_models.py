"""Role-choice reading on in-memory selections and agreement with `usage.marked_providers`.

Offline: uses synthetic configs and patched `config.session_records` with no disk or catalog reads.
"""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import config, role_choices, usage


def make_cfg(*, defaults=None, extra_models=None, providers=None):
    return {
        "providers": {**{f"p_{n}": {"mode": "subscription"} for n in ("acme", "bolt", "crux")},
                      **(providers or {})},
        "models": {
            "acme": {"harness": "h_acme", "model": "m_acme", "provider": "p_acme",
                     "effort": "medium", "exec_effort": "high", "review_effort": "low"},
            "bolt": {"harness": "h_bolt", "model": "m_bolt", "provider": "p_bolt", "effort": "low"},
            "crux": {"harness": "h_crux", "model": "m_crux", "provider": "p_crux",
                     "effort": "high", "review_effort": "xhigh"},
            **(extra_models or {}),
        },
        "defaults": {"orchestrator": "acme", "workers": ["acme", "bolt"]} if defaults is None else defaults,
    }


class MarkedRoleModels(unittest.TestCase):
    def test_legacy_behavior_without_role_choices(self):
        cfg = make_cfg()
        seat = {"orchestrator": "bolt", "back_to": "acme", "workers": ["acme", "bolt"],
                "efforts": {"acme": {"effort": "xhigh", "review_effort": "medium"}}}
        self.assertEqual({r: role_choices.marked(cfg, cfg["defaults"], r) for r in config.ROLE_EFFORTS},
                         {"orchestrator": {"acme": ["medium"]}, "executor": {"acme": ["high"], "bolt": ["low"]},
                          "reviewer": {"acme": ["low"], "bolt": ["low"]}})
        # Legacy seat precedence: back_to overrides orchestrator; seat efforts override config.
        self.assertEqual({r: role_choices.marked(cfg, seat, r) for r in config.ROLE_EFFORTS},
                         {"orchestrator": {"acme": ["xhigh"]}, "executor": {"acme": ["xhigh"], "bolt": ["low"]},
                          "reviewer": {"acme": ["medium"], "bolt": ["low"]}})
        # Empty legacy scalar effort strings are preserved for both seat overrides and defaults.
        blank = config._validate_session(cfg, "fix-api", {
            "orchestrator": "acme", "workers": ["acme"],
            "efforts": {"acme": {"effort": "", "exec_effort": "", "review_effort": ""}}})
        self.assertEqual({r: role_choices.marked(cfg, blank, r) for r in config.ROLE_EFFORTS},
                         {r: {"acme": [""]} for r in config.ROLE_EFFORTS})
        blank_cfg = copy.deepcopy(cfg)
        blank_cfg["models"]["acme"]["effort"] = ""
        self.assertEqual(role_choices.marked(blank_cfg, {"orchestrator": "acme", "workers": ["acme"]},
                                             "orchestrator"), {"acme": [""]})
        self.assertEqual(role_choices.marked(cfg, {**cfg["defaults"], "reviewers": []}, "reviewer"), {})
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.reviewers(cfg), ["acme", "bolt"])
            self.assertEqual(config.pair_marks(cfg, ["acme"], None), (["acme"], ["acme"]))
            self.assertEqual(config.pair_marks(cfg, ["acme"], []), (["acme"], []))
            self.assertEqual(config.audit(cfg)["reviewers"], ["acme", "bolt"])
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
        for bad_defaults, audit_tbl in (
            ({"orchestrator": "acme", "workers": ["acme"], "reviewers": ["bolt", 17]}, {"on": True}),
            ({"orchestrator": "acme", "workers": ["acme"], "reviewers": None}, {"on": True}),
            ({"orchestrator": "acme", "workers": ["bolt", 17]}, {"on": True, "workers": ["acme"]}),
        ):
            with self.assertRaisesRegex(config.Error, r"\[audit\]\.reviewers must list model names"):
                config.audit({**cfg, "defaults": bad_defaults, "audit": audit_tbl})
        with patch.object(config, "session_records", return_value={"fix-api": seat}):
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(config.marked_models(cfg, continued=True), {"acme", "bolt"})

    def test_multi_model_pool_distinct_efforts_independence_and_no_extra_reads(self):
        cfg = make_cfg()
        record = {
            "orchestrator": "acme", "workers": ["acme", "bolt"], "efforts": {"bolt": {"effort": "high"}},
            role_choices.FIELD: {
                "orchestrator": {"bolt": ["low", "high", "low"], "crux": ["medium"]},
                "executor": {"acme": ["low", "high", "low"], "crux": ["high"]},
                "reviewer": {"crux": ["medium"]},
            },
        }
        cfg_before, rec_before = copy.deepcopy(cfg), copy.deepcopy(record)
        with patch.object(config, "catalog_held", side_effect=AssertionError("catalog read")), \
                patch.object(config, "load", side_effect=AssertionError("disk read")), \
                patch.object(config, "session_records", side_effect=AssertionError("seat read")):
            orch = role_choices.marked(cfg, record, "orchestrator")
            execs = role_choices.marked(cfg, record, "executor")
            revs = role_choices.marked(cfg, record, "reviewer")
            empty = role_choices.marked(cfg, {**record, "reviewers": []}, "reviewer")
            exec_names = role_choices.names(record, "executor")
            rev_names = role_choices.names(record, "reviewer")
        self.assertEqual(orch, {"bolt": ["low", "high"], "crux": ["medium"]})
        self.assertEqual(execs, {"acme": ["low", "high"], "bolt": ["high"]})
        # Omitted reviewers follow workers by name only, not executor's multi-effort list.
        self.assertEqual(revs, {"acme": ["low"], "bolt": ["high"]})
        self.assertEqual((empty, exec_names, rev_names), ({}, ["acme", "bolt"], ["acme", "bolt"]))
        # Repeated efforts deduplicate in all three roles.
        dup = {"orchestrator": "acme", "workers": ["acme"],
               role_choices.FIELD: {r: {"acme": ["high", "low", "high"]} for r in config.ROLE_EFFORTS}}
        self.assertEqual({r: role_choices.marked(cfg, dup, r) for r in config.ROLE_EFFORTS},
                         {r: {"acme": ["high", "low"]} for r in config.ROLE_EFFORTS})
        # Mutating returned containers never leaks back into cfg, record, or later reads.
        orch["bolt"].append("xhigh")
        orch["acme"] = ["low"]
        execs["acme"].clear()
        exec_names.append("crux")
        rev_names.clear()
        self.assertEqual((cfg, record), (cfg_before, rec_before))
        self.assertEqual(role_choices.marked(cfg, record, "orchestrator"),
                         {"bolt": ["low", "high"], "crux": ["medium"]})
        self.assertEqual(role_choices.marked(cfg, record, "executor"),
                         {"acme": ["low", "high"], "bolt": ["high"]})
        with self.assertRaises(config.Error):
            role_choices.names(record, "unknown")

    def test_unoffered_sole_alternate_falls_back_in_marked_and_usage(self):
        # Alternate has a [models.*] entry with a missing provider or non-table scalar provider.
        for label, extra_providers, prov in (("missing", {}, "p_missing"),
                                             ("scalar", {"p_retired": False}, "p_retired")):
            with self.subTest(label):
                cfg = make_cfg(defaults={"orchestrator": "bolt", "workers": ["bolt"]},
                               providers=extra_providers,
                               extra_models={"orphan": {"harness": "h_orphan", "model": "m_orphan",
                                                        "provider": prov, "effort": "high"}})
                seat = {"orchestrator": "acme", "workers": [],
                        role_choices.FIELD: {"orchestrator": {"orphan": ["high"]}}}
                self.assertEqual(role_choices.marked(cfg, seat, "orchestrator"), {"acme": ["medium"]})
                with patch.object(config, "session_records", return_value={"fix-api": seat}):
                    self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
                    self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
                moved = {**seat, "orchestrator": "bolt", "back_to": "crux"}
                self.assertEqual(role_choices.marked(cfg, moved, "orchestrator"), {"crux": ["high"]})
                with patch.object(config, "session_records", return_value={"fix-api": moved}):
                    self.assertEqual(usage.marked_providers(cfg), {"p_bolt", "p_crux"})

    def test_active_model_outside_valid_pool_excluded_from_usage_but_kept_when_continued(self):
        cfg = make_cfg(defaults={"orchestrator": "bolt", "workers": []})
        seat = {"orchestrator": "acme", "back_to": "bolt", "workers": [],
                "continue_with": {"orchestrator": ["acme"], "workers": ["bolt"]},
                role_choices.FIELD: {"orchestrator": {"crux": ["medium", "high"]}}}
        with patch.object(config, "session_records", return_value={"fix-api": seat}):
            self.assertEqual(config.marked_models(cfg, continued=False), {"bolt", "crux"})
            self.assertEqual(usage.marked_providers(cfg), {"p_bolt", "p_crux"})
            self.assertEqual(config.marked_models(cfg, continued=True), {"acme", "bolt", "crux"})
            self.assertEqual(config.marked_models(cfg, records={}), {"bolt"})
        pooled = make_cfg(defaults={
            "orchestrator": "acme", "workers": ["bolt"],
            "continue_with": {"workers": ["crux"]},
            role_choices.FIELD: {"orchestrator": {"bolt": ["low"]}},
        })
        self.assertEqual(config.marked_models(pooled, continued=False, records={}), {"bolt"})
        self.assertEqual(config.marked_models(pooled, continued=True, records={}), {"bolt", "crux"})

    def test_sparse_callers_and_malformed_raw_records_agree_with_usage(self):
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.marked_models({"defaults": {"orchestrator": "acme", "workers": ["bolt"]}}),
                             {"acme", "bolt"})
            self.assertEqual(config.marked_models({}), set())
        cfg = make_cfg(defaults={"orchestrator": "acme", "workers": []})
        bad_eff = {"orchestrator": "acme", "workers": ["bolt"], "reviewers": ["bolt"],
                   "efforts": {"acme": None},
                   role_choices.FIELD: {r: {"bolt": ["high"]} for r in config.ROLE_EFFORTS}}
        self.assertEqual({r: role_choices.marked(cfg, bad_eff, r) for r in config.ROLE_EFFORTS},
                         {r: {"bolt": ["high"]} for r in config.ROLE_EFFORTS})
        for seat, role, expected in (
            ({"orchestrator": "acme"}, "executor", {}),
            ({"orchestrator": "acme", "reviewers": ["bolt"]}, "reviewer", {"bolt": ["low"]}),
            ({"orchestrator": "acme", "reviewers": []}, "reviewer", {}),
            ({"orchestrator": "acme", "workers": {"bolt": True}}, "executor", {}),
            ({"orchestrator": "acme", "workers": ["bolt", {}]}, "executor", {"bolt": ["low"]}),
            ({"orchestrator": "acme", "workers": [], "reviewers": {"bolt": True}}, "reviewer", {}),
            ({"orchestrator": "acme", "workers": [], "reviewers": ["bolt", {}]}, "reviewer", {"bolt": ["low"]}),
            ({"orchestrator": ["bolt"], "workers": []}, "orchestrator", {}),
        ):
            want_prov = {"p_acme", *(cfg["models"][n]["provider"] for n in expected)}
            with patch.object(config, "session_records", return_value={"fix-api": seat}):
                self.assertEqual(usage.marked_providers(cfg), want_prov)
            self.assertEqual(role_choices.marked(cfg, seat, role), expected)
        raw_seats = {
            "not-a-dict": "bad", "empty": {},
            "bad-field": {"orchestrator": "bolt", "back_to": 99, "workers": "no",
                          "reviewers": 12, "continue_with": "no", role_choices.FIELD: "bad"},
            "bad-pool": {"orchestrator": "bolt", role_choices.FIELD: {"orchestrator": ["no"]}},
            "bad-efforts": {"orchestrator": "bolt",
                            role_choices.FIELD: {"orchestrator": {"crux": [], "acme": "high"}}},
        }
        with patch.object(config, "session_records", return_value=raw_seats):
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.marked_models({**cfg, "defaults": "bad"}, continued=False), set())
            self.assertEqual(usage.marked_providers({**cfg, "defaults": "bad"}), set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
