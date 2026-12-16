"""Partial edits to [defaults] in real config files under a throwaway HOME."""

import tomllib
import unittest
from unittest.mock import patch

from test_default_role_choices import A, B, ChoiceFiles
from agentkit import config, menu
from agentkit.role_choices import FIELD, set_choices

EXTRA = {FIELD: {"executor": A}}


class SparseDefaultMarks(ChoiceFiles):
    def setUp(self):
        super().setUp()
        self.team = dict(self.marks, reviewers=["b"], continue_with={"workers": ["c"]},
                         role_choices={"executor": A, "reviewer": B})
        self.bad = dict(self.marks, role_choices={"executor": {"a": ["high", "xhgih"]}})
        self.shipped = self.root / "shipped.toml"
        self.shipped.write_text(config.dump(self.cfg))
        self.stack.enter_context(patch.object(config, "DEFAULT_CONFIG_NAME", self.shipped))

    def stored(self):
        return tomllib.loads(self.path.read_text())["defaults"]

    def racing(self, write):
        """Another writer's `write` lands once, right after the next config read, refused or not."""
        read, writes = config._load, [write]

        def then_write(*args, **kwargs):
            try:
                return read(*args, **kwargs)
            finally:
                while writes:
                    writes.pop()()
        return patch.object(config, "_load", side_effect=then_write)

    def save(self, edit, expected, cfg=None):
        config.save(self.cfg if cfg is None else cfg, edit)
        self.assertEqual((self.stored(), config.load()["defaults"]), (expected, expected))

    def test_clearing_an_empty_role_leaves_a_fresh_home_untouched(self):
        fresh = self.root / "fresh"
        with patch.object(config, "HOME", fresh):
            self.assertEqual(set_choices("executor", {}), self.marks)
            self.assertFalse(fresh.exists())
            fresh.mkdir()
            self.assertEqual((set_choices("executor", {}), list(fresh.iterdir())), (self.marks, []))
            fresh.rmdir()
            with self.racing(lambda: config.save({}, EXTRA)):     # a first save after this read
                self.assertEqual(set_choices("executor", {}), self.marks)
            self.assertEqual(config.load()["defaults"], self.marks | EXTRA)

    def test_an_empty_clear_refuses_a_broken_role_untouched_and_replacing_it_repairs(self):
        broken = dict(self.team, role_choices={**self.team[FIELD], "executor": {"a": ["high", "high"]}})
        for home, existed in ((self.root / "fresh", False), (config.HOME, True)):   # a first save either way
            with patch.object(config, "HOME", home):
                for defaults, refusal in ((dict(self.team, role_choices=[]), "table of roles"),
                                          (broken, r"executor\.a")):
                    self.shipped.write_text(config.dump(dict(self.cfg, defaults=defaults)))
                    with patch.object(config, "ensure_dirs", side_effect=AssertionError):   # no folders
                        self.refused(set_choices, "orchestrator", {}, message=refusal)
                    self.assertEqual(home.exists(), existed)
                self.assertEqual(set_choices("executor", A), self.team)
                self.assertEqual(tomllib.loads((home / config.CONFIG_NAME).read_text())["defaults"], self.team)
        with patch.object(config, "HOME", self.root / "raced"), self.racing(lambda: set_choices("executor", {})), \
                patch.object(config, "ensure_dirs", wraps=config.ensure_dirs) as made:
            self.assertEqual(set_choices("executor", {}), dict(self.team, role_choices={"reviewer": B}))
        made.assert_called_once()   # the other writer's: finding the role cleared, this clear makes none

    def test_clear_respects_a_reset_while_waiting_for_the_lock(self):
        self.write(self.marks | EXTRA)
        with patch.object(config.fcntl, "flock", side_effect=lambda *_: self.path.unlink()):
            self.assertEqual(set_choices("executor", {}), self.marks)
        self.assertFalse(self.path.exists())

    def test_invalid_choices_refused_before_creation_and_on_edit(self):
        self.refused(config.save, dict(self.cfg, defaults=self.bad))
        self.refused(config.save, dict(self.cfg, defaults=self.bad), {"orchestrator": "b"})
        self.refused(config.save, self.cfg, self.bad)
        config.save(self.cfg)
        self.refused(config.save, self.cfg, self.bad)
        self.refused(config.save, self.cfg, {"orchestrator": "b", FIELD: self.bad[FIELD]})
        for role, choices in (("executor", self.bad[FIELD]["executor"]), ("fixer", {}), ("executor", []),
                              ("executor", {"a": ["high", "high"]}), ("orchestrator", {"gone": ["high"]}),
                              ("reviewer", {"c": ["high", "xhigh"]})):
            self.refused(set_choices, role, choices)
        for key in ("orchestrator", "workers", "reviewers"):
            self.refused(config.save, self.cfg, {**self.marks, key: None, FIELD: {"orchestrator": A}}, message=key)

    def test_catalog_refresh_checks_only_new_words_and_a_sparse_edit_keeps_the_rest(self):
        config.save(dict(self.cfg, defaults=self.marks | EXTRA))
        self.listed(["high"])
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            before, cfg = self.path.read_bytes(), config.load()
            self.assertEqual((cfg["defaults"], self.path.read_bytes()), (self.marks | EXTRA, before))
            config.save(cfg, cfg["defaults"])
            self.assertEqual(set_choices("executor", A)[FIELD], EXTRA[FIELD])
        self.refused(set_choices, "executor", {"a": ["high", "xhigh", "xhgih"]})
        self.refused(set_choices, "reviewer", A)
        self.refused(set_choices, "executor", {**A, "b": ["balanced", "xhigh"]})
        set_choices("executor", A | B)
        set_choices("reviewer", B)
        config.save(dict(self.cfg, max_runs=2))     # settings alone keep the stored marks
        config.save(config.load(), {"orchestrator": "b"})
        cfg = config.load()
        self.assertEqual((cfg["max_runs"], cfg["defaults"]["orchestrator"], cfg["defaults"]["workers"]),
                         (2, "b", ["a", "b"]))
        self.assertEqual((self.reopened("executor"), self.reopened("reviewer")), (A | B, {"a": ["high"], **B}))
        self.listed(["high", "deep"])
        choices = {"executor": {**B, "a": ["xhigh", "deep"]}, "reviewer": B}
        config.save(cfg, {FIELD: choices})
        self.assertEqual((self.stored()[FIELD], config.load()["defaults"][FIELD]), (choices, choices))

    def test_first_partial_save_checks_choices_supplied_only_by_the_caller(self):
        edit = {"reviewers": ["b"]}
        for before in (None, "max_runs = 4\n"):
            if before:
                self.path.write_text(before)
            self.refused(config.save, dict(self.cfg, defaults=self.bad), edit, message="xhgih")
            self.save(edit, self.marks | EXTRA | edit, dict(self.cfg, defaults=self.marks | EXTRA))

    def test_effort_edit_uses_stored_tiers_before_supplied_defaults(self):
        models = {k: v for k, v in self.cfg.items() if k != "defaults"}
        self.path.write_text(config.dump(models))
        self.save(EXTRA, dict(orchestrator="a", workers=["a"], **EXTRA), dict(self.cfg, defaults=self.team))
        self.path.write_text(config.dump(dict(models, tiers={"A": ["c"], "B": ["b", "c"]})))
        self.save({FIELD: {"executor": B}}, {"orchestrator": "c", "workers": ["b"], FIELD: {"executor": B}})

    def test_first_partial_save_keeps_shipped_choices_only_for_the_same_model(self):
        self.shipped.write_text(config.dump(dict(self.cfg, defaults=self.marks | EXTRA)))
        self.listed(["high"])
        for before in (None, "max_runs = 4\n"):
            for edit in ({"reviewers": ["b"]}, {"orchestrator": "b", "workers": ["b"]}):
                self.path.unlink(missing_ok=True)
                if before:
                    self.path.write_text(before)
                if "reviewers" in edit:
                    cfg = config.load()
                    cfg["providers"]["bolt"] = {}
                    cfg["models"]["a"]["provider"] = "bolt"
                    self.refused(config.save, cfg, edit, message="xhigh")
                self.save(edit, dict(self.marks, **edit, **EXTRA), config.load())

    def test_partial_edits_and_repairs_keep_accepted_efforts_after_the_listing_narrows(self):
        self.shipped.write_text(config.dump(dict(self.cfg, defaults=self.team)))
        cfg = config.load()
        self.listed(["high"])
        self.path.write_text("money = []\n")
        self.save({"orchestrator": "c"}, dict(self.team, orchestrator="c"), dict(cfg, money={"currency": "EUR"}))
        self.assertEqual(config.load()["money"], {"currency": "EUR"})
        self.save({"workers": ["a"]}, dict(self.team, workers=["a"], orchestrator="c"))
        self.save({"orchestrator": "b"}, dict(self.team, workers=["a"], orchestrator="b"))
        self.path.unlink()
        broken = dict(cfg, defaults=dict(self.team, continue_with=5))
        self.shipped.write_text(config.dump(broken))
        self.save({"continue_with": self.team["continue_with"]}, self.team, broken)

    def test_first_sparse_save_and_invalid_stored_defaults(self):
        sparse = {"orchestrator": "a"}
        for defaults, edit in ((sparse | EXTRA, None), (sparse, EXTRA)):
            self.path.unlink(missing_ok=True)
            config.save(dict(self.cfg, defaults=defaults), edit)
            self.assertEqual(config.load()["defaults"], dict(sparse, workers=["a"], **EXTRA))
        team = {"orchestrator": "b", "workers": ["b"]}
        self.path.unlink()
        self.refused(config.save, dict(self.cfg, defaults=self.marks | EXTRA), team)  # unsaved: new
        self.path.write_text('defaults = ["broken"]\n')
        self.refused(config.save, dict(self.cfg, max_runs=3), message="defaults")
        self.write(self.marks | EXTRA)
        self.path.write_text(self.path.read_text().replace("[defaults]", "[[defaults]]"))
        self.refused(config.save, self.cfg, {"reviewers": ["b"]}, message="table")

    def test_legacy_empty_workers_keep_their_builder_when_reviewers_are_named(self):
        config.save(self.cfg, {"orchestrator": "b", "workers": []})
        self.path.write_text(self.path.read_text() + "# by hand\n")
        seat = config.session_path("fix-api")
        seat.write_text('{"orchestrator": "b", "workers": ["a"]}')     # a save adds its efforts
        before = self.path.read_bytes(), seat.read_bytes()
        self.assertEqual(set_choices("executor", {})["workers"], ["a"])
        self.assertEqual((self.path.read_bytes(), seat.read_bytes()), before)
        self.assertEqual(set_choices("executor", A)["workers"], ["a"])
        self.save({"reviewers": ["b"]}, dict(EXTRA, orchestrator="b", workers=["a"], reviewers=["b"]), config.load())
        self.assertEqual(self.reopened("executor"), A)

    def test_empty_groups_stay_empty_and_a_new_team_reviews_with_its_workers(self):
        self.write({"orchestrator": "a", "workers": [], "reviewers": []})
        self.save({"orchestrator": "b"}, {"orchestrator": "b", "workers": [], "reviewers": []})
        self.save({"workers": ["b"]}, {"orchestrator": "b", "workers": ["b"], "reviewers": []})
        self.save({"orchestrator": "a", "workers": ["b"]}, {"orchestrator": "a", "workers": ["b"]})
        self.assertEqual(self.reopened("reviewer"), {"b": ["high"]})
        self.save({"workers": []}, {"orchestrator": "a", "workers": [], "reviewers": ["b"]})

    def test_builder_edit_keeps_active_and_dormant_reviewer_efforts(self):
        self.write(dict(self.team, role_choices={"executor": A, "reviewer": A | B}))
        config.save(self.cfg, {"workers": ["b"], FIELD: {"executor": B}})
        self.assertEqual(self.stored()[FIELD], {"executor": B, "reviewer": A | B})

    def test_repair_only_replaces_the_named_effort_role(self):
        for role, choices in self.team[FIELD].items():
            for write in (set_choices, lambda r, c: config.save(self.cfg, {FIELD: {r: c}})):
                bad = {next(iter(choices)): [False]}
                self.write(dict(self.team, role_choices={**self.team[FIELD], role: bad}))
                self.refused(write, "orchestrator", {})
                write(role, choices)
                self.assertEqual(self.stored(), self.team)
        self.write(dict(self.team, role_choices=[]))
        self.refused(config.save, self.cfg, {"orchestrator": "c"})
        self.save(self.team, self.team)
        self.save(dict(self.marks, role_choices={}), dict(self.marks, continue_with=self.team["continue_with"]))

    def test_an_edit_repairs_the_mark_it_names_and_refuses_one_it_leaves(self):
        self.listed(["high"])
        for key, fix, other in (("orchestrator", "b", {"reviewers": ["a"]}),
                                ("workers", ["c"], {"orchestrator": "b"}),
                                ("reviewers", ["c"], {"orchestrator": "b"}),
                                ("continue_with", {"reviewers": ["a"]}, {"orchestrator": "b"})):
            with self.subTest(key=key):
                self.write({**self.team, key: 5})
                self.refused(config.save, self.cfg, other, message=key)
                self.save({key: fix}, {**self.team, key: fix})

    def test_repairs_keep_implicit_groups_and_refuse_unrepaired_workers(self):
        fixed = {"continue_with": {"workers": ["b"]}}
        for before, edit, after in (
                ({"workers": 5}, {"workers": []}, {"workers": [], "reviewers": ["a"]}),
                ({"workers": [], "continue_with": 5}, {"reviewers": ["c"], **fixed},
                 {"workers": ["a"], "reviewers": ["c"], **fixed}),
                ({"workers": ["b"], "continue_with": 5}, {"workers": [], **fixed},
                 {"workers": [], "reviewers": ["b"], **fixed})):
            self.write({"orchestrator": "a", **before})
            self.save(edit, {"orchestrator": "a", **after})
        for malformed in (5, "b", ["b", "b"], [False]):
            self.write({"orchestrator": "a", "workers": malformed})
            self.refused(config.save, self.cfg, {"reviewers": ["c"]}, message=r"\.workers")

    def test_unmarked_choices_survive_and_fail_explicit_edits(self):
        table = {"reviewer": A}
        config.save(self.cfg, dict(self.marks, reviewers=["a"], role_choices=table))
        with patch.object(menu, "_saving", side_effect=lambda work, _doing: work()):
            self.assertFalse(menu.defaults_mark(config.load(), config.load()["defaults"], "a", 2))
        self.assertEqual(config.load()["defaults"]["reviewers"], [])
        config.save(self.cfg, dict(self.marks, reviewers=["b"]))
        self.listed(["high"])
        cfg = config.load()
        self.refused(config.save, cfg, {FIELD: table})
        self.refused(config.save, cfg, {FIELD: {**table, "executor": B}})
        self.refused(set_choices, "reviewer", A)
        self.refused(set_choices, "reviewer", A | B)
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            config.save(cfg, cfg["defaults"])
        set_choices("executor", B)
        config.save(cfg, {**cfg["defaults"], FIELD: {**table, "executor": B}})
        config.save(self.cfg, self.marks)
        self.assertEqual(set_choices("executor", {})[FIELD], table)
        set_choices("reviewer", {})
        self.assertEqual(self.stored(), self.marks)

    def test_read_checks_structure_without_consulting_the_catalog_or_rewriting(self):
        with patch.object(config, "catalog_held", side_effect=AssertionError):
            for table in [[], {"other": {}}, {"reviewer": "a"}, *({"executor": {"a": w}} for w in (
                    "high", [], [False], [[]], ["high", " "], ["high", "high"]))]:
                with self.subTest(table=table):
                    self.write(dict(self.marks, role_choices=table))
                    self.refused(config.load)


if __name__ == "__main__":
    unittest.main()
