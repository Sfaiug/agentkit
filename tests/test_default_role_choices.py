"""[defaults]' effort choices are checked against the marks new seats take and each model's
kept listing, in real config files under a throwaway HOME. Offline."""

import copy
import json
import tomllib
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu
from agentkit.role_choices import FIELD, REMOVED, marked, set_choices

A, B = {"a": ["high", "xhigh"]}, {"b": ["balanced", "deep"]}


class ChoiceFiles(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = config.HOME / config.CONFIG_NAME
        self.marks = {"orchestrator": "a", "workers": ["a", "b"]}
        self.cfg = {"defaults": self.marks, "providers": {"acme": {}}, "models": {
            name: dict(harness="echo", model=f"acme-{name}", effort="high", provider="acme")
            for name in "abc"}}
        self.listed(["high", "xhigh"])
        # only the kept listing answers: a live one would ask a harness
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))

    def listed(self, efforts):
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"models": [{"id": "acme-a", "efforts": efforts},
                                               {"id": "acme-b", "efforts": B["b"]}]}))

    def write(self, defaults, **settings):
        self.path.write_text(config.dump({**self.cfg, **settings, "defaults": defaults}))

    def reopened(self, role=None):
        cfg = config.load()
        return cfg if role is None else marked(cfg, cfg["defaults"], role)

    def marked_everywhere(self):
        return {role: self.reopened(role) for role in config.ROLE_EFFORTS}

    def refused(self, operation, *args, message=FIELD):
        before = self.path.read_bytes() if self.path.exists() else None
        with self.assertRaisesRegex(config.Error, message):
            operation(*args)
        self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)


class DefaultRoleChoices(ChoiceFiles):
    def test_unsupported_or_malformed_choices_are_refused_before_any_write(self):
        bad = {"executor": {"a": ["high", "xhgih"]}}
        self.refused(config.save, {**self.cfg, "defaults": {**self.marks, FIELD: bad}})
        self.refused(config.save, self.cfg, {**self.marks, FIELD: bad})
        self.refused(config.save, self.cfg, {FIELD: bad})
        for malformed in (None, [], {**self.marks, FIELD: None}, {**self.marks, FIELD: []}):
            self.refused(config.save, {**self.cfg, "defaults": malformed}, {FIELD: {"executor": A}},
                         message="table")
        config.save({**self.cfg, "max_runs": 2}, {FIELD: {"executor": A}})   # a first write is cfg's
        self.assertEqual((self.reopened()["max_runs"], self.reopened("executor")), (2, {**A, "b": ["high"]}))
        config.save(self.cfg)
        for edit in ({**self.marks, FIELD: bad}, {FIELD: bad}, {FIELD: None}, {FIELD: []},
                     {FIELD: {"fixer": {}}}, {FIELD: {"executor": None}}):
            self.refused(config.save, self.cfg, edit)
        for role, choices in (("executor", {"a": ["high", "high"]}), ("executor", {"a": None}),
                              ("executor", {"a": []}), ("executor", {"a": ["high", " "]}),
                              ("executor", {"a": "high"}), ("fixer", A), (["executor"], {}),
                              ("executor", {"b": ["xhigh"]}),   # a's word, not b's
                              ("reviewer", {"c": ["high"]}), ("orchestrator", {"gone": ["high"]})):
            self.refused(set_choices, role, choices)
        set_choices("executor", {**A, "b": ["deep"]})
        self.assertEqual(self.reopened("executor"), {**A, "b": ["deep"]})
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            for table in ([], {"fixer": {}}, {"executor": "a"}, *(
                    {"executor": {"a": w}} for w in ("high", [], [False], ["high", " "], ["high", "high"]))):
                self.write({**self.marks, FIELD: table})
                self.refused(config.load)
            for key in ("workers", "reviewers"):    # refused, not passed over by a settings save
                self.write({**self.marks, key: [False], FIELD: {"executor": A}})
                self.refused(config.save, {**self.cfg, "max_runs": 4}, message=key)
            self.write({**self.marks, FIELD: {"reviewer": {"c": ["unlisted"]}}})
            before = self.path.read_bytes()     # a dormant pair reads as written
            self.assertEqual(self.reopened()["defaults"][FIELD], {"reviewer": {"c": ["unlisted"]}})
            self.assertEqual(self.path.read_bytes(), before)

    def test_legacy_empty_workers_mark_the_first_model_and_explicit_empty_groups_none(self):
        for write in (lambda role, choices: config.save(config.load(), {FIELD: {role: choices}}),
                      set_choices):
            self.write({"orchestrator": "b", "workers": []})
            self.assertEqual(self.reopened()["defaults"]["workers"], ["a"])
            self.refused(write, "executor", B)  # b orchestrates and builds nothing
            write("executor", A)
            write("reviewer", A)
            self.assertEqual(tomllib.loads(self.path.read_text())["defaults"]["workers"], [])
            self.assertEqual((self.reopened("executor"), self.reopened("reviewer")), (A, A))
        self.write({"orchestrator": "a", "workers": [], "reviewers": []})
        for role in ("executor", "reviewer"):
            self.refused(config.save, config.load(), {FIELD: {role: A}})
            self.refused(set_choices, role, A)
        set_choices("orchestrator", A)
        self.assertEqual(self.reopened()["defaults"][FIELD], {"orchestrator": A})

    def test_dormant_choices_survive_snapshots_and_refuse_an_explicit_resubmission(self):
        config.save(self.cfg, {**self.marks, "reviewers": ["a"], FIELD: {"reviewer": A}})
        cfg = config.load()
        with patch.object(menu, "_saving", side_effect=lambda work, _doing: work()):
            for name in ("b", "a"):     # the reviewer mark moves to b
                self.assertEqual(menu.defaults_mark(cfg, cfg["defaults"], name, 2), "")
        cfg = self.reopened()
        self.assertEqual((cfg["defaults"]["reviewers"], cfg["defaults"][FIELD]),
                         (["b"], {"reviewer": A}))
        self.assertEqual(self.reopened("reviewer"), {"b": ["high"]})
        self.refused(config.save, cfg, {FIELD: {"reviewer": A, "executor": B}})
        self.refused(set_choices, "reviewer", A)
        self.refused(config.save, cfg, {**cfg["defaults"], FIELD: {"reviewer": {"a": ["high"]}}})
        self.listed(["high"])   # a's listing drops xhigh
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            config.save(cfg, cfg["defaults"])
            config.save({**cfg, "max_runs": 2})
        cfg = self.reopened()
        self.assertEqual((cfg["max_runs"], cfg["defaults"][FIELD]), (2, {"reviewer": A}))
        with patch.object(menu, "_saving", side_effect=lambda work, _doing: work()):
            self.assertEqual(menu.defaults_mark(cfg, cfg["defaults"], "a", 2), "")
        self.assertEqual(self.reopened("reviewer"), {"b": ["high"], **A})
        set_choices("reviewer", A)      # accepted words stay accepted
        self.refused(set_choices, "reviewer", {"a": ["high", "xhigh", "low"]})
        set_choices("executor", B)
        set_choices("executor", {})
        self.assertEqual(self.reopened()["defaults"][FIELD], {"reviewer": A})
        set_choices("reviewer", {})
        self.assertNotIn(FIELD, tomllib.loads(self.path.read_text())["defaults"])

    def test_a_choices_only_save_writes_over_the_latest_config(self):
        config.save({**self.cfg, "max_runs": 2})
        stale = config.load()
        latest = {"orchestrator": "b", "workers": ["a"], "reviewers": ["b"],
                  "continue_with": {"workers": ["b"]}, "custom": "kept"}
        config.save({**stale, "max_runs": 4}, latest)
        self.refused(config.save, stale, {FIELD: {"executor": B}})  # b builds only in `stale`
        config.save(stale, {FIELD: {"reviewer": B}})
        cfg = self.reopened()
        self.assertEqual((cfg["max_runs"], {key: cfg["defaults"][key] for key in latest}),
                         (4, latest))
        self.assertEqual((cfg["defaults"][FIELD], self.reopened("reviewer")), ({"reviewer": B}, B))
        self.write({"orchestrator": "b", "workers": ["b"]}, models={"b": self.cfg["models"]["b"]})
        config.save(stale, {FIELD: {"executor": B}})
        self.assertEqual((list(self.reopened()["models"]), self.reopened("executor")), (["b"], B))
        for text, message in (("max_runs = 4\n[defaults", "config.toml"),
                              ("max_runs = 4\nmoney = []\n", "money")):
            self.path.write_text(text)
            self.refused(config.save, stale, {FIELD: {"executor": B}}, message=message)
        self.write({"orchestrator": "b", "workers": ["b"]})
        (shipped := self.root / "shipped.toml").write_bytes(self.path.read_bytes())
        self.path.write_text("max_runs = 4\n")
        with patch.object(config, "DEFAULT_CONFIG_NAME", shipped):
            config.save({**stale, "max_gates": 3}, {FIELD: {"executor": B}})
            cfg = self.reopened()
            self.assertEqual((cfg["max_runs"], cfg.get("max_gates"), self.reopened("executor")),
                             (4, None, B))

    def test_a_save_mending_refused_choices_checks_them_and_still_keeps_seat_efforts(self):
        for stored, mended in (({"executor": {"a": ["xhgih", "xhgih"]}}, {"executor": {"a": ["xhgih"]}}),
                               ({"reviewer": {"c": ["high", "high"]}}, {"reviewer": {"c": ["high"]}})):
            self.write({**self.marks, FIELD: stored})
            self.refused(config.save, self.cfg, {**self.marks, FIELD: mended})
        self.write({**self.marks, FIELD: {"executor": {"a": ["high", "high"]}}})
        (seat := config.session_path("acme")).parent.mkdir(parents=True, exist_ok=True)
        seat.write_text(json.dumps(self.marks))
        lowered = {**self.cfg["models"]["a"], "effort": "low"}
        config.save({**self.cfg, "models": {**self.cfg["models"], "a": lowered}},
                    {**self.marks, FIELD: {"executor": A}})
        self.assertEqual(config.load_session(config.load(), "acme")["efforts"]["a"]["effort"], "high")
        self.assertEqual(self.reopened("executor"), {**A, "b": ["high"]})

    def test_reassigning_an_alias_checks_every_effort_against_the_new_model(self):
        self.write({**self.marks, FIELD: {"executor": A}})
        self.listed(["xhigh"])
        cfg = config.load()
        cfg["models"]["a"]["model"] = "acme-b"
        self.refused(config.save, cfg, message="unknown effort 'high'")
        self.refused(config.save, cfg, {**self.marks, FIELD: {"executor": {"a": ["high", "balanced"]}}},
                     message="unknown effort 'high'")
        config.save(cfg, {**self.marks, FIELD: {"executor": {"a": B["b"]}}})
        self.assertEqual(self.reopened("executor")["a"], B["b"])

    def test_restoring_a_model_checks_its_dormant_choices_without_requiring_a_mark(self):
        self.write({**self.marks, "orchestrator": "b", FIELD: {"executor": A}})
        cfg = config.load()
        entry = cfg["models"]["a"]
        config.save(config.remove_model(cfg, "a"))
        cfg = config.load()
        cfg["models"]["a"] = cfg["models"]["b"]
        self.refused(config.save, cfg, message="unknown effort 'high'")
        self.refused(config.save, cfg, self.marks, message="unknown effort 'high'")
        config.add_model(config.load(), entry, "a")
        restored = config.load()
        self.assertEqual(restored["models"]["a"], entry)
        self.assertEqual(restored["defaults"][FIELD], {"executor": A})
        self.assertEqual(restored["defaults"]["workers"], ["b"])

    def test_removed_alias(self):
        both, left = {role: A | B for role in config.ROLE_EFFORTS}, dict.fromkeys(config.ROLE_EFFORTS, A)
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        listing = json.loads(kept.read_text())["models"]    # the replacement offers b's words and more
        kept.write_text(json.dumps({"models": [*listing, {"id": "acme-new", "efforts": [*B["b"], "max"]}]}))
        models = {**self.cfg["models"], "b": {**self.cfg["models"]["b"], "provider": "bolt"}}
        models["c"] = {**models["b"], "model": "acme-c"}
        original = {"providers": {"acme": {}, "bolt": {}}, "models": models, "custom": {"held": [1]}}
        other = {**models["b"], "model": "acme-new"}

        def removed(remove=config.remove_model, name="b", choices=both):
            self.write({**self.marks, "reviewers": ["a", "b"], FIELD: choices}, **original)
            config.save(remove(config.load(), name))
            config.save({**config.load(), "max_runs": 3})   # b stays absent over a settings save
            self.assertEqual(self.marked_everywhere(), left)
            return config.load()

        def adding(cfg, entry, name="b"):
            return {**cfg, "providers": original["providers"], "models": {**cfg["models"], name: entry}}

        for entry in (other, {**models["b"], "harness": "other"}, {**models["b"], "provider": "acme"}):
            with self.subTest(entry=entry), patch.object(config, "efforts", return_value=[*B["b"], "max"]):
                gap = removed()
                new = adding(gap, entry)
                config.save(new)
                for _ in range(2):
                    self.assertEqual(self.marked_everywhere(), left)
                    stored = tomllib.loads(self.path.read_text())
                    self.assertEqual((stored["defaults"][FIELD], stored["custom"]), (left, {"held": [1]}))
                    self.assertNotIn(REMOVED, stored["defaults"])
                    config.save({**config.load(), "max_runs": 4})
                # selected on a page still holding what it read while b was absent
                config.save(new, {**gap["defaults"], "workers": ["a", "b"], "reviewers": ["a", "b"]})
                picked = {**A, "b": ["high"]}   # its own effort
                self.assertEqual(self.marked_everywhere(), {**left, "executor": picked, "reviewer": picked})

        # one config page removes b, takes another in and marks it
        self.write({**self.marks, "reviewers": ["a", "b"], FIELD: both}, **original)
        cfg = config.load()
        with patch.object(menu, "_saving", side_effect=lambda work, _doing: work()):
            for edit in (lambda: config.remove_model(cfg, "b"), lambda: cfg["models"].update(b=other)):
                before = copy.deepcopy(cfg)
                edit()
                self.assertEqual(menu._saved(cfg, cfg, before), "")
            self.assertEqual(menu.defaults_mark(cfg, cfg["defaults"], "b", 1), "")
        self.assertEqual(self.marked_everywhere(), {**left, "executor": {**A, "b": ["high"]}})

        for wrote in (lambda cfg: self.path.write_text(config.dump(cfg)), config.save):  # by hand, or saved
            wrote(adding(removed(), other))
            self.assertEqual(self.marked_everywhere(), left)
            removed()
            wrote(adding(config.load(), models["b"]))       # the same model returns
            config.save({**config.load(), "max_runs": 5})
            defaults = config.load()["defaults"]
            self.assertEqual(defaults[FIELD], both)
            self.assertNotIn(REMOVED, defaults)

        # b returning must still offer its words, and while its entry is half written they wait
        gap, listed = removed(), kept.read_text()
        kept.write_text(listed.replace(', "deep"', "", 1))
        self.refused(config.save, adding(gap, models["b"]), message="unknown effort 'deep'")
        kept.write_text(listed)
        for missing in ("effort", "model"):
            for entry, expected in ((models["b"], both), (other, left)):
                with self.subTest(missing=missing, entry=entry):
                    half = {key: value for key, value in entry.items() if key != missing}
                    self.path.write_text(config.dump(adding(removed(), half)))
                    config.save({**config.load(), "max_runs": 5})
                    config.save(adding(config.load(), entry))
                    defaults = config.load()["defaults"]
                    self.assertEqual((defaults[FIELD], REMOVED in defaults), (expected, False))

        gap = removed()     # choices made for the replacement as it is added are its own
        chosen = {**both, "executor": {**A, "b": ["max"]}}
        config.save(adding(gap, other), {**gap["defaults"], "workers": ["a", "b"], FIELD: chosen})
        self.assertEqual(config.load()["defaults"][FIELD], {**left, "executor": {**A, "b": ["max"]}})

        # one provider takes both names: only the one another model takes loses its choices
        gap = removed(config.remove_provider, "bolt", {**both, "orchestrator": {**A, **B, "c": ["high"]}})
        self.assertEqual(gap["defaults"][REMOVED].keys(), {"b", "c"})
        config.save(adding(gap, other))
        self.assertEqual(config.load()["defaults"][REMOVED].keys(), {"c"})
        config.save(adding(config.load(), models["c"], "c"))
        self.assertEqual(config.load()["defaults"][FIELD], {**left, "orchestrator": {**A, "c": ["high"]}})

        # an unticked configured model keeps its choices with nothing beside them
        self.write({**self.marks, "workers": ["a"], FIELD: {"executor": A | B}}, **original)
        config.save({**config.load(), "max_runs": 6})
        stored = tomllib.loads(self.path.read_text())["defaults"]
        self.assertEqual((stored[FIELD], REMOVED in stored), ({"executor": A | B}, False))

    def test_settings_save_leaves_an_unresolvable_model_and_its_choices_alone(self):
        models = self.cfg["models"]
        missing = dict(models["a"])
        del missing["effort"]
        for entry in (missing, dict(models["a"], model=42)):
            with self.subTest(entry=entry):
                self.write({**self.marks, FIELD: {"executor": A}}, models={**models, "a": entry})
                cfg = config.load()
                cfg["max_runs"] = 3
                config.save(cfg)
                self.assertEqual(config.load(), cfg)

    def test_previous_scalar(self):
        marks = {"orchestrator": "a", "workers": ["a"], "reviewers": ["a", "b"]}
        (shipped := self.root / "shipped.toml").write_text(config.dump({**self.cfg, "defaults": marks}))
        self.stack.enter_context(patch.object(config, "DEFAULT_CONFIG_NAME", shipped))
        self.listed(["xhigh"])      # a runs high, which its listing dropped
        deep = {"b": ["high", "deep"]}  # b ran high only as a reviewer
        for start, text in (("no file", None), ("settings", "max_runs = 3\n"),
                            ("full", shipped.read_text())):
            for role in config.ROLE_EFFORTS:
                with self.subTest(start=start, role=role):
                    self.path.unlink(missing_ok=True)
                    if text:
                        self.path.write_text(text)
                    cfg = config.load()

                    def save(a, choices):
                        models = {**cfg["models"], "a": {**cfg["models"]["a"], **a}}
                        config.save({**cfg, "models": models},
                                    {**marks, "workers": ["a", "b"], FIELD: {role: choices}})
                    self.refused(save, {"effort": "low"}, {"a": ["low", "xhigh"]}, message="'low'")
                    self.refused(save, {"model": "acme-b"}, {"a": ["high", "balanced"]},
                                 message="'high'")
                    pair = {"a": ["high", "xhigh"]}
                    if role == "reviewer":
                        pair = {**pair, **deep}
                    else:
                        self.refused(save, {}, deep, message="'high'")
                    save({}, pair)
                    self.assertEqual(self.reopened()["defaults"][FIELD], {role: pair})
        orchestrate = lambda cfg: config.save(cfg, {**marks, FIELD: {"orchestrator": {"a": ["high", "xhigh"]}}})
        self.write({**marks, FIELD: {"orchestrator": {"b": ["balanced"]}}})     # b orchestrated
        self.refused(orchestrate, {**self.cfg, "models": {"a": self.cfg["models"]["a"]}}, message="'high'")
        bolt = {**self.cfg["models"]["b"], "provider": "bolt"}  # a orchestrated while b was dormant
        self.write({**marks, FIELD: {"orchestrator": {"b": ["balanced"]}}}, models={**self.cfg["models"], "b": bolt})
        orchestrate({**self.cfg, "providers": {"acme": {}, "bolt": {}}})
        self.assertEqual(self.reopened("orchestrator"), {"a": ["high", "xhigh"]})
        for text in (config.dump({**self.cfg, "defaults": {**marks, FIELD: "broken"}}),
                     config.dump({**self.cfg, "defaults": {**marks, FIELD: {"executor": "broken"}}}),
                     shipped.read_text().replace('orchestrator = "a"', f"orchestrator = 0x{'f' * 4000}")):
            self.path.write_text(text)      # load() refused it: it showed no effort
            self.refused(config.save, self.cfg, {**marks, FIELD: {"executor": {"a": ["high", "xhigh"]}}},
                         message="'high'")
        config.save(self.cfg, marks)
        self.assertEqual(self.reopened()["defaults"], marks)

if __name__ == "__main__":
    unittest.main()
