"""In-memory draft effort lists keep legacy scalar strings alongside newly ticked levels,
while stored role_choices validation still refuses blank, duplicate, or unlisted efforts.

Offline: uses synthetic configs and throwaway HOME kept catalogs with no live provider calls.
"""

import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config
from agentkit.role_choices import FIELD, checked, marked, set_choices


def _cfg(*, exec_effort="high", review_effort="low"):
    return {
        "providers": {"p_acme": {"mode": "subscription"}, "p_bolt": {"mode": "subscription"}},
        "models": {
            "acme": {"harness": "echo", "model": "acme-a", "provider": "p_acme",
                     "effort": "medium", "exec_effort": exec_effort, "review_effort": review_effort},
            "bolt": {"harness": "echo", "model": "acme-b", "provider": "p_bolt",
                     "effort": "low", "exec_effort": "medium", "review_effort": "high"},
        },
        "defaults": {"orchestrator": "acme", "workers": ["acme", "bolt"], "reviewers": ["acme", "bolt"]},
    }


class LegacyDraftEfforts(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        for attr in ("catalog", "catalog_held", "load", "session_records"):
            patch.object(config, attr, side_effect=AssertionError(f"unexpected {attr}")).start()

    def test_executor_and_reviewer_keep_legacy_scalars_alone_and_with_new_efforts(self):
        for role, other, key, bolt_want, other_bolt in (
            ("executor", "reviewer", "exec_effort", ["medium"], ["high"]),
            ("reviewer", "executor", "review_effort", ["high"], ["medium"]),
        ):
            for scalar in ("", " ", "medium", "high"):
                cfg = _cfg(**{key: scalar})
                base = {"orchestrator": "acme", "workers": ["acme", "bolt"], "reviewers": ["acme", "bolt"],
                        "efforts": {"acme": {key: scalar}}}
                cases = [
                    ([scalar], [scalar]),
                    ([scalar, "xhigh"], [scalar, "xhigh"]),
                    (["xhigh", scalar], [scalar, "xhigh"]),
                    ([scalar, "xhigh", scalar, "xhigh"], [scalar, "xhigh"]),
                    (["xhigh", scalar, "xhigh", scalar], [scalar, "xhigh"]),
                ]
                if scalar in ("", " "):
                    cases.extend([([scalar, "high"], [scalar, "high"]),
                                  (["high", scalar], [scalar, "high"])])
                for levels, want in cases:
                    with self.subTest(role=role, scalar=scalar, levels=levels):
                        draft = {**base, FIELD: {
                            role: {"acme": levels},
                            other: {"acme": ["low", "medium"]},
                            "orchestrator": {"acme": ["medium"]},
                        }}
                        got = marked(cfg, draft, role)
                        self.assertEqual(got, {"acme": want, "bolt": bolt_want})
                        self.assertEqual(len(got["acme"]), len(set(got["acme"])))
                        self.assertEqual(marked(cfg, draft, other),
                                         {"acme": ["low", "medium"], "bolt": other_bolt})
                        self.assertEqual(marked(cfg, draft, "orchestrator"), {"acme": ["medium"]})

    def test_implicit_reviewers_stay_independent_of_executor_draft(self):
        cfg = _cfg(exec_effort="", review_effort=" ")
        base = {"orchestrator": "acme", "workers": ["acme", "bolt"],
                "efforts": {"acme": {"exec_effort": "", "review_effort": " "}}}
        exec_draft = {**base, FIELD: {"executor": {"acme": ["", "xhigh"]}}}
        self.assertEqual(marked(cfg, exec_draft, "executor"), {"acme": ["", "xhigh"], "bolt": ["medium"]})
        self.assertEqual(marked(cfg, exec_draft, "reviewer"), {"acme": [" "], "bolt": ["high"]})
        rev_draft = {**base, FIELD: {"reviewer": {"acme": [" ", "xhigh"]}}}
        self.assertEqual(marked(cfg, rev_draft, "reviewer"), {"acme": [" ", "xhigh"], "bolt": ["high"]})
        self.assertEqual(marked(cfg, rev_draft, "executor"), {"acme": [""], "bolt": ["medium"]})

    def test_malformed_missing_and_empty_lists_preserve_scalar_fallback(self):
        for role, other, key, fallback in (
            ("executor", "reviewer", "exec_effort", "high"),
            ("reviewer", "executor", "review_effort", "low"),
            ("executor", "reviewer", "exec_effort", ""),
            ("reviewer", "executor", "review_effort", " "),
        ):
            cfg = _cfg(**{key: fallback})
            base = {"orchestrator": "acme", "workers": ["acme", "bolt"], "reviewers": ["acme", "bolt"]}
            # Missing role_choices, missing role, and missing model entry all fall back to scalar.
            for record, bolt_want in (
                (base, ["medium"] if role == "executor" else ["high"]),
                ({**base, FIELD: {other: {"acme": ["xhigh"]}}}, ["medium"] if role == "executor" else ["high"]),
                ({**base, FIELD: {role: {"bolt": [" ", "xhigh"]}}}, [" ", "xhigh"]),
            ):
                with self.subTest(role=role, fallback=fallback, bolt_want=bolt_want):
                    self.assertEqual(marked(cfg, record, role), {"acme": [fallback], "bolt": bolt_want})
            # Empty list and malformed non-string or non-list entries fall back to scalar, leaving siblings intact.
            for bad in ([], [1], [None], [False], ["", 1], [" ", None], ["xhigh", False],
                        ["high", ["xhigh"]], "xhigh", None, {}):
                with self.subTest(role=role, fallback=fallback, bad=bad):
                    draft = {**base, FIELD: {role: {"acme": bad, "bolt": [" ", "xhigh"]}}}
                    self.assertEqual(marked(cfg, draft, role), {"acme": [fallback], "bolt": [" ", "xhigh"]})


class StoredRoleChoicesValidation(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = config.HOME / config.CONFIG_NAME
        self.cfg = _cfg()
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError("live catalog")))
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"models": [
            {"id": "acme-a", "efforts": ["low", "medium", "high", "xhigh"]},
            {"id": "acme-b", "efforts": ["low", "medium", "high"]},
        ]}))
        config.save(self.cfg)

    def _refused(self, fn, *args, message=FIELD):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(config.Error, message):
            fn(*args)
        self.assertEqual(self.path.read_bytes(), before)

    def test_stored_choices_still_refuse_blank_whitespace_and_unlisted_efforts(self):
        for role in ("executor", "reviewer"):
            for bad in ([""], [" "], ["\t"], ["", "xhigh"], ["xhigh", ""],
                        [" ", "xhigh"], ["xhigh", " "], ["high", "high"]):
                with self.subTest(role=role, bad=bad):
                    rec = {**self.cfg["defaults"], FIELD: {role: {"acme": bad}}}
                    with self.assertRaisesRegex(config.Error, "distinct nonblank efforts"):
                        checked(rec, "[defaults]", self.cfg, marks=self.cfg["defaults"], explicit=(role,))
                    self._refused(config.save, self.cfg, {FIELD: {role: {"acme": bad}}},
                                  message="distinct nonblank efforts")
                    self._refused(set_choices, role, {"acme": bad}, message="distinct nonblank efforts")
            # Catalog check remains intact for newly added effort names.
            self._refused(set_choices, role, {"acme": ["high", "unlisted"]}, message="unknown effort")
            self._refused(set_choices, role, {"bolt": ["xhigh"]}, message="unknown effort")
            set_choices(role, {"acme": ["high", "xhigh"]})
            reopened = config.load()
            self.assertEqual(marked(reopened, reopened["defaults"], role)["acme"], ["high", "xhigh"])
        # On-disk config.toml with blank or whitespace efforts is still refused on load.
        with patch.object(config, "catalog_held", side_effect=AssertionError("catalog read")):
            for bad in ([""], [" "], ["", "xhigh"], [" ", "xhigh"]):
                self.path.write_text(config.dump({
                    **self.cfg,
                    "defaults": {**self.cfg["defaults"], FIELD: {"executor": {"acme": bad}}},
                }))
                with self.assertRaisesRegex(config.Error, "distinct nonblank efforts"):
                    config.load()


if __name__ == "__main__":
    unittest.main()
