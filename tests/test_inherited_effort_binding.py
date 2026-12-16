"""A first personal save keeps accepted efforts only for the same configured model."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, orch, staffing, transitions, usage, worker
from agentkit.role_choices import FIELD


class InheritedEfforts(Sandbox):
    def setUp(self):
        super().setUp()
        self.home = config.HOME / config.CONFIG_NAME
        self.shipped = self.root / "shipped.toml"
        self.stack.enter_context(patch.object(config, "DEFAULT_CONFIG_NAME", self.shipped))
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))
        self.pair = ["high", "xhigh"]
        self.defaults = {"orchestrator": "a", "workers": ["a", "b"],
                         FIELD: {"executor": {"a": self.pair}}}
        self.cfg = {"defaults": self.defaults, "providers": {"acme": {}, "bolt": {}},
                    "models": {name: dict(provider="acme", harness="echo", model=f"acme-{name}",
                                         effort="high") for name in "ab"}}
        self.shipped.write_text(config.dump(self.cfg))
        self.listed(["high"])

    def listed(self, efforts):
        for harness in ("echo", "other"):
            kept = config._kept(harness) / f"{config.DEFAULT_ACCOUNT}.json"
            kept.parent.mkdir(parents=True, exist_ok=True)
            ids = ("acme-a", "acme-b", "acme-c", config.DEFAULT_MODEL)
            kept.write_text(json.dumps({"models": [{"id": model, "efforts": efforts} for model in ids]}))

    def refused(self, cfg, word="xhigh", *, missing=None):
        before = self.home.read_bytes() if self.home.exists() else None
        message = (rf"\[models\.a\] is missing '{missing}'" if missing
                   else rf"\.a: unknown effort '{word}'")
        with self.assertRaisesRegex(config.Error, message):
            config.save(cfg)
        self.assertEqual(self.home.read_bytes() if self.home.exists() else None, before)

    def test_first_full_save_keeps_both_efforts(self):
        for settings in (None, "max_runs = 3\n"):
            with self.subTest(settings=settings):
                if settings:
                    self.home.write_text(settings)
                cfg = config.load()
                cfg["models"]["a"].update(effort="low", label="New", account="second")
                with patch.object(config, "catalog_held", side_effect=AssertionError):
                    config.save(cfg)
                saved = config.load()
                self.assertEqual(saved["defaults"][FIELD], self.defaults[FIELD])
                self.assertEqual(saved["models"], cfg["models"])
                self.assertEqual(saved.get("max_runs"), 3 if settings else None)

    def test_the_harness_default_has_one_effective_id(self):
        self.cfg["models"]["a"]["model"] = config.DEFAULT_MODEL
        self.shipped.write_text(config.dump(self.cfg))
        cfg = config.load()
        cfg["models"]["a"]["model"] = ""
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            config.save(cfg)
        self.assertEqual(config.load()["defaults"][FIELD], self.defaults[FIELD])

    def test_only_complete_models_can_share_accepted_words(self):
        valid = dict(self.cfg["models"]["a"], model=config.DEFAULT_MODEL)
        no_model = {k: v for k, v in valid.items() if k != "model"}
        no_effort = {k: v for k, v in valid.items() if k != "effort"}
        for old, new, missing in (
                (no_model, valid, None),
                (dict(valid, model=42), valid, None),
                (no_effort, valid, None),
                (valid, no_model, "model"),
                (valid, no_effort, "effort")):
            with self.subTest(old=old, new=new):
                self.home.write_text("max_runs = 3\n")
                self.cfg["models"]["a"] = old
                self.shipped.write_text(config.dump(self.cfg))
                cfg = config.load()
                cfg["models"]["a"] = new
                self.refused(cfg, missing=missing)

    def test_empty_choices_need_no_extra_reads(self):
        reads = []
        for choices in ({}, {FIELD: {}}, {FIELD: {"executor": {}}}):
            self.home.write_text("max_runs = 3\n")
            cfg = config.load()
            cfg["defaults"] = {"workers": ["a"], **choices}
            with patch.object(config, "_read_toml", wraps=config._read_toml) as read:
                config.save(cfg)
            reads.append(sum(call.args == (self.shipped,) for call in read.call_args_list))
            self.assertNotIn(FIELD, config.load()["defaults"])
        self.assertEqual(reads, [reads[0]] * 3)

    def test_repair_does_not_need_a_valid_previous_config(self):
        cfg = config.load()
        self.home.write_text("money = []\n")
        with self.assertRaisesRegex(config.Error, "money"):
            config.load()
        config.save(cfg)
        self.assertEqual(config.load()["defaults"][FIELD], self.defaults[FIELD])

    def test_repair_cannot_keep_words_from_a_malformed_pair(self):
        cfg = config.load()
        self.defaults[FIELD]["executor"]["a"] = ["xhigh", "xhigh"]
        self.shipped.write_text(config.dump(self.cfg))
        self.refused(cfg)

    def test_each_part_of_the_binding_matters_and_only_for_its_own_model(self):
        self.home.write_text("max_runs = 2\n")
        self.defaults[FIELD]["executor"]["b"] = self.pair
        self.shipped.write_text(config.dump(self.cfg))
        for key, value in (("model", "acme-c"), ("provider", "bolt"), ("harness", "other")):
            with self.subTest(key=key):
                cfg = config.load()
                cfg["models"]["a"][key] = value
                self.refused(cfg)
        cfg = config.load()
        cfg["models"]["a"]["model"] = "acme-c"
        cfg["defaults"][FIELD]["executor"]["a"] = ["high"]
        config.save(cfg)
        self.assertEqual(config.load()["defaults"][FIELD],
                         {"executor": {"a": ["high"], "b": self.pair}})

    def test_choices_only_compares_the_models_after_refresh(self):
        self.home.write_text("max_runs = 3\n")
        stale = config.load()
        stale["models"]["a"]["model"] = "acme-c"
        config.save(stale, {FIELD: self.defaults[FIELD]})
        saved = config.load()
        self.assertEqual(saved["models"], self.cfg["models"])
        self.assertEqual(saved["defaults"][FIELD], self.defaults[FIELD])

    def test_new_words_and_roles_need_the_listing(self):
        cfg = config.load()
        cfg["defaults"][FIELD]["reviewer"] = {"a": self.pair}
        self.refused(cfg)
        del cfg["defaults"][FIELD]["reviewer"]
        cfg["defaults"][FIELD]["executor"]["a"].append("xhgih")
        self.refused(cfg, "xhgih")

    def test_unsaved_choices_have_no_history(self):
        del self.defaults[FIELD]
        self.shipped.write_text(config.dump(self.cfg))
        cfg = config.load()
        cfg["defaults"][FIELD] = {"executor": {"a": ["high", "xhgih"]}}
        self.refused(cfg, "xhgih")
        self.listed(self.pair)
        cfg["defaults"][FIELD]["executor"]["a"] = self.pair
        config.save(cfg)
        self.assertEqual(config.load()["defaults"][FIELD], cfg["defaults"][FIELD])

    def test_home_models_without_defaults_inherit_nothing(self):
        self.home.write_text(config.dump({k: v for k, v in self.cfg.items() if k != "defaults"}))
        cfg = config.load()
        cfg["defaults"] = self.defaults
        self.refused(cfg)

    def test_non_text_model_fields_are_refused_before_save_or_worker_startup(self):
        self.home.write_text("max_runs = 3\n")
        before = self.home.read_bytes()
        cfg = config.load()
        cfg["models"]["a"]["model"] = 42
        cfg["defaults"][FIELD] = {"executor": {"a": ["high"]}}
        with self.assertRaisesRegex(config.Error, r"\[models\.a\]\.model must be text"):
            config.save(cfg)
        self.assertEqual(self.home.read_bytes(), before)
        with patch.object(config, "adapter", return_value=self.root / "unused"), \
                patch.object(worker, "auth_ok", side_effect=AssertionError("checked auth")), \
                patch.object(worker.hand_in, "start", side_effect=AssertionError("started turn")):
            cases = [
                ("harness", 42, "executor", r"\[models\.a\]\.harness must be text"),
                ("model", 42, "executor", r"\[models\.a\]\.model must be text"),
                ("model", 1 << 16000, "executor", r"\[models\.a\]\.model must be text"),
                ("provider", 42, "executor", r"\[models\.a\]\.provider must be text"),
                ("provider", 1 << 16000, "executor", r"\[models\.a\]\.provider must be text"),
                ("effort", 42, "executor", r"\[models\.a\]\.effort must be text"),
                ("exec_effort", 42, "executor", r"\[models\.a\]\.exec_effort must be text"),
                ("review_effort", 42, "reviewer", r"\[models\.a\]\.review_effort must be text"),
            ]
            for index, (field, value, role, message) in enumerate(cases):
                with self.subTest(worker=field, role=role, value=type(value).__name__):
                    cfg = config.load()
                    cfg["models"]["a"][field] = value
                    out = self.root / f"turn-{index}"
                    with self.assertRaisesRegex(config.Error, message):
                        worker.call(cfg, "a", "", self.root, out, role=role)
                    self.assertFalse((out / "pending").exists())
            for field, message in (("model", r"\[models\.a\]\.model must be text"),
                                   ("effort", r"\[models\.a\]\.effort must be text")):
                with self.subTest(seat_command=field):
                    cfg = config.load()
                    cfg["models"]["a"][field] = 42
                    with self.assertRaisesRegex(config.Error, message):
                        orch.command(cfg, "a")
            cfg = config.load()
            cfg["providers"]["acme"] = 1
            out = self.root / "turn-scalar-provider"
            with self.assertRaisesRegex(config.Error, r"\[models\.a\]\.provider='acme' has no"):
                worker.call(cfg, "a", "", self.root, out)
            self.assertFalse((out / "pending").exists())
            with self.assertRaisesRegex(config.Error, r"\[models\.a\]\.provider='acme' has no"):
                orch.command(cfg, "a")

    def test_malformed_spare_and_historical_writer_keep_valid_picks_and_evidence(self):
        cfg = {
            "providers": {"acme": {}, "bolt": {}},
            "models": {
                "a": dict(provider="acme", harness="echo", model="acme-a", effort="high"),
                "spare": dict(provider="bolt", harness="echo", model=42, effort="high"),
            },
            "defaults": {"orchestrator": "a", "workers": ["a", "spare"],
                         "reviewers": ["a", "spare"]},
        }
        self.home.write_text(config.dump(cfg))
        loaded = config.load()
        with patch.object(usage, "harness_unready",
                          side_effect=lambda *a, **k: "not logged in" if k.get("provider") == "bolt" else None):
            seen = usage.readiness(loaded, usage.Readings())
        self.assertEqual(seen.harnesses[("echo", "bolt")], "not logged in")
        spent = usage.Readings({"bolt": {"meters": [{"name": "week", "used": 100}]}})
        for role, readings in (("executor", seen), ("reviewer", spent)):
            with self.subTest(role=role):
                self.assertEqual(staffing.ready_order(loaded, readings, role=role, quiet=True),
                                 ["a"])
        self.assertIsNone(staffing.run_refusal(loaded, seen, ["a"], want_exec="a",
                                               want_review=False, reviewers=["spare"]))
        entry = lambda provider: dict(provider=provider, harness="echo", model="default",
                                      effort="high")
        hist = {"models": {"builder": entry("acme"), "same": entry("acme"),
                           "other": entry("bolt")},
                "providers": {"acme": {}, "bolt": {}}}
        state = {**config.run_marks(hist, None), "executor": "builder", "reviewer": "same",
                 "workers": ["builder"], "reviewers": ["same", "other"],
                 "review_pending": {"round": 1}}
        current = deepcopy(hist)
        current["models"]["builder"]["model"] = 42
        with patch.object(config, "current_session", return_value=None):
            self.assertEqual(staffing.resume_models(current, {}, state), ("builder", "other"))
        completed = {**state, "reviewer": "other", "state": "done", "verdict": "PASS",
                     "review": dict(executor="builder", executor_provider="acme",
                                    reviewer="other", reviewer_provider="bolt",
                                    returncode=0, verdict="PASS", done_when=True)}
        self.assertTrue(transitions.review_pass(completed, current, ended=True))
        self.assertEqual(transitions.history_ending(completed, current)["review_pair"],
                         "other provider")

    def test_non_text_efforts_preserve_saved_seat_efforts_history_and_repairs(self):
        base = {
            "providers": {"acme": {}},
            "models": {"a": dict(provider="acme", harness="echo", model="acme-a",
                                 effort="high", exec_effort="high", review_effort="low")},
            "defaults": {"orchestrator": "a", "workers": ["a"],
                         FIELD: {"executor": {"a": self.pair}}},
        }
        self.home.write_text(config.dump(base))
        config.save_session(config.load(), "acme", "a", ["a"])
        for field in ("effort", "exec_effort", "review_effort"):
            with self.subTest(seat=field):
                bad = {**base, "models": {"a": {**base["models"]["a"], field: 42}}}
                self.home.write_text(config.dump(bad))
                current = config.load()
                held = config.load_session(current, "acme")
                self.assertEqual(config.model(config.at_efforts(current, held), "a"),
                                 base["models"]["a"])
        for field, role, want in (("effort", "executor", "high"),
                                  ("exec_effort", "reviewer", "low"),
                                  ("review_effort", "executor", "high")):
            with self.subTest(record=field):
                state = {"efforts": {"a": {**config.efforts_of(base["models"]["a"]), field: 42}}}
                config.record_role(base, state, role, "a")
                self.assertEqual(tuple(state.get(f"{role}_{k}") for k in ("harness", "model", "effort")),
                                 ("echo", "acme-a", want))
        for field in ("effort", "exec_effort", "review_effort"):
            with self.subTest(repair=field):
                self.home.write_text("max_runs = 3\n")
                self.shipped.write_text(config.dump(
                    {**base, "models": {"a": {**base["models"]["a"], field: 42}}}))
                repair = config.load()
                repair["models"]["a"][field] = base["models"]["a"][field]
                config.save(repair)
                self.assertEqual(config.load()["defaults"][FIELD], base["defaults"][FIELD])


if __name__ == "__main__":
    unittest.main()
