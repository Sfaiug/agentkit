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
        "providers": providers if providers is not None else {
            "p_acme": {"mode": "subscription"},
            "p_bolt": {"mode": "subscription"},
            "p_crux": {"mode": "subscription"},
        },
        "models": {
            "acme": {"harness": "h_acme", "model": "m_acme", "provider": "p_acme",
                     "effort": "medium", "exec_effort": "high", "review_effort": "low"},
            "bolt": {"harness": "h_bolt", "model": "m_bolt", "provider": "p_bolt",
                     "effort": "low"},
            "crux": {"harness": "h_crux", "model": "m_crux", "provider": "p_crux",
                     "effort": "high", "review_effort": "xhigh"},
            **(extra_models or {}),
        },
        "defaults": defaults if defaults is not None else {
            "orchestrator": "acme",
            "workers": ["acme", "bolt"],
        },
    }


class MarkedRoleModels(unittest.TestCase):
    def test_legacy_behavior_without_role_choices(self):
        cfg = make_cfg()
        seat = {"orchestrator": "bolt", "back_to": "acme", "workers": ["acme", "bolt"],
                "efforts": {"acme": {"effort": "xhigh", "review_effort": "medium"}}}
        self.assertEqual(role_choices.marked(cfg, cfg["defaults"], "orchestrator"),
                         {"acme": ["medium"]})
        self.assertEqual(role_choices.marked(cfg, cfg["defaults"], "executor"),
                         {"acme": ["high"], "bolt": ["low"]})
        self.assertEqual(role_choices.marked(cfg, cfg["defaults"], "reviewer"),
                         {"acme": ["low"], "bolt": ["low"]})
        # Legacy seat precedence: back_to overrides orchestrator; seat efforts override config.
        self.assertEqual(role_choices.marked(cfg, seat, "orchestrator"), {"acme": ["xhigh"]})
        self.assertEqual(role_choices.marked(cfg, seat, "executor"),
                         {"acme": ["xhigh"], "bolt": ["low"]})
        self.assertEqual(role_choices.marked(cfg, seat, "reviewer"),
                         {"acme": ["medium"], "bolt": ["low"]})
        # Explicit empty reviewers stay empty while omitted reviewers follow workers.
        empty_rev = {**cfg["defaults"], "reviewers": []}
        self.assertEqual(role_choices.marked(cfg, empty_rev, "reviewer"), {})
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.reviewers(cfg), ["acme", "bolt"])
            self.assertEqual(config.pair_marks(cfg, ["acme"], None), (["acme"], ["acme"]))
            self.assertEqual(config.pair_marks(cfg, ["acme"], []), (["acme"], []))
            self.assertEqual(config.audit(cfg)["reviewers"], ["acme", "bolt"])
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
        with patch.object(config, "session_records", return_value={"fix-api": seat}):
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(config.marked_models(cfg, continued=True), {"acme", "bolt"})

    def test_multi_model_pool_role_lists_independence_and_no_extra_reads(self):
        cfg = make_cfg()
        record = {
            "orchestrator": "acme",
            "workers": ["acme", "bolt"],
            "efforts": {"bolt": {"effort": "high"}},
            role_choices.FIELD: {
                "orchestrator": {"bolt": ["low", "high"], "crux": ["medium"]},
                "executor": {"acme": ["low", "high"], "crux": ["high"]},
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
        self.assertEqual(empty, {})
        self.assertEqual(exec_names, ["acme", "bolt"])
        self.assertEqual(rev_names, ["acme", "bolt"])
        # Mutating returned containers never leaks back into cfg, record, or later reads.
        orch["bolt"].append("xhigh")
        orch["acme"] = ["low"]
        execs["acme"].clear()
        exec_names.append("crux")
        rev_names.clear()
        self.assertEqual(cfg, cfg_before)
        self.assertEqual(record, rec_before)
        self.assertEqual(role_choices.marked(cfg, record, "orchestrator"),
                         {"bolt": ["low", "high"], "crux": ["medium"]})
        self.assertEqual(role_choices.marked(cfg, record, "executor"),
                         {"acme": ["low", "high"], "bolt": ["high"]})
        with self.assertRaises(config.Error):
            role_choices.names(record, "unknown")

    def test_unoffered_sole_alternate_falls_back_in_marked_and_usage(self):
        # Pin the previous report failure: alternate has a [models.*] entry but no provider table.
        cfg = make_cfg(
            defaults={"orchestrator": "bolt", "workers": ["bolt"]},
            extra_models={"orphan": {"harness": "h_orphan", "provider": "p_missing",
                                     "effort": "high"}},
        )
        seat = {
            "orchestrator": "acme",
            "workers": [],
            role_choices.FIELD: {"orchestrator": {"orphan": ["high"]}},
        }
        self.assertEqual(role_choices.marked(cfg, seat, "orchestrator"), {"acme": ["medium"]})
        with patch.object(config, "session_records", return_value={"fix-api": seat}):
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
        # When back_to is set and the sole alternate is unoffered, fallback uses back_to.
        moved = {**seat, "orchestrator": "bolt", "back_to": "crux"}
        self.assertEqual(role_choices.marked(cfg, moved, "orchestrator"), {"crux": ["high"]})
        with patch.object(config, "session_records", return_value={"fix-api": moved}):
            self.assertEqual(usage.marked_providers(cfg), {"p_bolt", "p_crux"})

    def test_active_model_outside_valid_pool_excluded_from_usage_but_kept_when_continued(self):
        cfg = make_cfg(defaults={"orchestrator": "bolt", "workers": []})
        seat = {
            "orchestrator": "acme",
            "back_to": "bolt",
            "workers": [],
            "continue_with": {"orchestrator": ["acme"], "workers": ["bolt"]},
            role_choices.FIELD: {"orchestrator": {"crux": ["medium", "high"]}},
        }
        with patch.object(config, "session_records", return_value={"fix-api": seat}):
            self.assertEqual(config.marked_models(cfg, continued=False), {"bolt", "crux"})
            self.assertEqual(usage.marked_providers(cfg), {"p_bolt", "p_crux"})
            self.assertEqual(config.marked_models(cfg, continued=True), {"acme", "bolt", "crux"})

    def test_sparse_callers_and_malformed_raw_records_never_break_reports(self):
        sparse = {"defaults": {"orchestrator": "acme", "workers": ["bolt"]}}
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.marked_models(sparse), {"acme", "bolt"})
            self.assertEqual(config.marked_models({}), set())
        cfg = make_cfg(defaults={"orchestrator": "acme", "workers": []})
        raw_seats = {
            "not-a-dict": "bad",
            "empty": {},
            "bad-field": {"orchestrator": "bolt", "back_to": 99, "workers": "no",
                          "reviewers": 12, "continue_with": "no", role_choices.FIELD: "bad"},
            "bad-pool": {"orchestrator": "bolt", role_choices.FIELD: {"orchestrator": ["no"]}},
            "bad-efforts": {"orchestrator": "bolt",
                            role_choices.FIELD: {"orchestrator": {"crux": [], "acme": "high"}}},
        }
        with patch.object(config, "session_records", return_value=raw_seats):
            self.assertEqual(config.marked_models(cfg, continued=False), {"acme", "bolt"})
            self.assertEqual(usage.marked_providers(cfg), {"p_acme", "p_bolt"})
        # Missing or malformed defaults also keep reports working.
        no_defaults = {**cfg, "defaults": "bad"}
        with patch.object(config, "session_records", return_value={}):
            self.assertEqual(config.marked_models(no_defaults, continued=False), set())
            self.assertEqual(usage.marked_providers(no_defaults), set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
