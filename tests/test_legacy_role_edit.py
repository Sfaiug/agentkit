"""A partial edit of the default roles keeps the team the file means, legacy [tiers] written by
the names seats took, whatever config the caller holds, in a real file under a throwaway HOME.
Offline."""

import json
import re
import tomllib
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config
from agentkit.role_choices import FIELD, marked


def _model(name):
    return {"harness": "echo", "model": f"acme-{name}", "effort": "high", "provider": "acme"}


class LegacyRoleEdit(Sandbox):
    def setUp(self):
        super().setUp()
        self.path = config.HOME / config.CONFIG_NAME
        # only the kept listing answers: a live one would ask a harness
        self.stack.enter_context(patch.object(config, "catalog", side_effect=AssertionError))
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"models": [
            {"id": f"acme-{name}", "efforts": ["high"]} for name in ("one", "two", "three")]}))

    def write(self, names=("one", "two", "three"), **tables):
        self.path.write_text(config.dump({
            "models": {name: _model(name) for name in names}, "providers": {"acme": {}}, **tables}))

    def write_tiers(self, a, b, names=("one", "two", "three")):
        self.write(names, tiers={"A": a, "B": b, "pace_margin": 7})

    def assert_saved(self, want):
        """The file holds `want` and the margin where the tiers were, and reads back as it."""
        saved = tomllib.loads(self.path.read_text())
        self.assertNotIn("tiers", saved)
        self.assertEqual((saved["pace_margin"], saved["defaults"]), (7, want))
        reopened = config.load()
        self.assertEqual((reopened["pace_margin"], reopened["defaults"]), (7, want))

    def reintroduce(self, *names):
        saved = tomllib.loads(self.path.read_text())
        saved["models"].update({name: _model(name) for name in names})
        self.path.write_text(config.dump(saved))

    def test_a_role_edit_keeps_the_legacy_roles_it_leaves(self):
        for b, edit, roles in (
                (["two", "three"], {"reviewers": ["one"]}, {"workers": ["two"]}),
                (["three"], {"reviewers": ["two"]}, {"workers": ["one"]}),  # load's first model
                (["removed", "two", "three"], {"reviewers": ["one"]}, {"workers": ["two"]}),
                (["two", "three"], {"workers": ["one"]}, {"reviewers": ["two"]}),
                (["two", "three"], {"orchestrator": "one"}, {"workers": ["two"]})):
            want = {"orchestrator": "three", **roles, **edit}
            for caller in (config.load, lambda: {"max_runs": 3}):
                self.write_tiers(["three"], b)
                config.save(caller(), edit)
                self.assert_saved(want)
                self.reintroduce("removed")
                self.assertEqual(config.load()["defaults"], want)

    def test_an_effort_edit_takes_the_team_the_file_means_over_a_stale_callers(self):
        self.write(defaults={"orchestrator": "two", "workers": ["two"]})
        stale = config.load()
        for tables in ({}, {"tiers": {"A": [], "B": ["two"]}}):    # each means one for both roles
            self.write(**tables)
            before = self.path.read_bytes()
            with self.assertRaisesRegex(config.Error, "marked for that role"):
                config.save(stale, {FIELD: {"executor": {"two": ["high"]}}})
            self.assertEqual(self.path.read_bytes(), before)
            choice = {"executor": {"one": ["high"]}}
            config.save(stale, {FIELD: choice})
            want = {"orchestrator": "one", "workers": ["one"], FIELD: choice}
            self.assertEqual((tomllib.loads(self.path.read_text())["defaults"],
                              config.load()["defaults"]), (want, want))

    def test_a_caller_holding_only_settings_takes_the_team_from_the_file(self):
        for a, b, orchestrator, builder in ((["two"], ["two"], "two", "one"),
                                            (["former"], ["removed"], "one", "one"),  # none offered
                                            (["former"], ["removed", "two"], "one", "two")):
            self.write_tiers(a, b, names=("one", "two"))
            choice = {"executor": {builder: ["high"]}}
            config.save({"max_runs": 3}, {FIELD: choice})
            want = {"orchestrator": orchestrator, "workers": [builder], FIELD: choice}
            self.assert_saved(want)
            self.reintroduce("former", "removed")    # a retired name never comes back
            reopened = config.load()
            self.assertEqual(reopened["defaults"], want)
            self.assertEqual(marked(reopened, reopened["defaults"], "executor"), choice["executor"])

    def test_a_malformed_tier_is_refused_until_an_edit_replaces_it(self):
        for a, b, edit, want in (
                ([1], ["removed", "two"], {"orchestrator": "one"},
                 {"orchestrator": "one", "workers": ["two"]}),
                (["former"], ["two", "two"], {"workers": ["two"]},
                 {"orchestrator": "one", "workers": ["two"], "reviewers": ["one"]})):
            self.write_tiers(a, b, names=("one", "two"))
            before = self.path.read_bytes()
            with self.assertRaisesRegex(config.Error, f"^{re.escape(str(self.path))}: "):
                config.load()
            with self.assertRaisesRegex(config.Error, f"\\[defaults\\]\\.{next(iter(edit))}"):
                config.save({"max_runs": 3}, {FIELD: {"executor": {}}})
            self.assertEqual(self.path.read_bytes(), before)
            config.save({"max_runs": 3}, edit)
            self.assert_saved(want)     # the other tier by the names seats took
            self.reintroduce("former", "removed")
            self.assertEqual(config.load()["defaults"], want)

    def test_an_edit_mends_the_malformed_mark_it_replaces_whoever_calls(self):
        wanted = {"orchestrator": "one", "workers": ["two"], "reviewers": ["one"],
                  "continue_with": {"workers": ["one"]}}
        self.write(defaults=wanted)
        full = config.load()
        for field, malformed in (("orchestrator", 7), ("workers", [False]),
                                 ("reviewers", ["one", "one"]), ("continue_with", 7)):
            for caller in (full, {"max_runs": 3}):
                self.write(defaults={**wanted, field: malformed})
                config.save(caller, {field: wanted[field]})
                self.assertEqual((tomllib.loads(self.path.read_text())["defaults"],
                                  config.load()["defaults"]), (wanted, wanted))


if __name__ == "__main__":
    unittest.main()
