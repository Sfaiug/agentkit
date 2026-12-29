"""Removing a model or a subscription cannot leave a new session's role without its marks."""

import copy
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, role_choices


class OnlyMark(Sandbox):
    def refused(self, remove, name, role):
        before = copy.deepcopy(self.cfg)
        with self.assertRaises(config.Error) as caught:
            remove(self.cfg, name)
        self.assertEqual(str(caught.exception),
                         f"Opus 5.5 is the only {role} marked for new sessions: mark another first")
        self.assertEqual(self.cfg, before)

    def test_each_role_keeps_its_only_mark(self):
        for role, defaults in (
                ("orchestrator", dict(orchestrator="opus", workers=["opus"])),
                ("builder", dict(orchestrator="astra", workers=["opus"])),
                ("reviewer", dict(orchestrator="astra", workers=["astra"], reviewers=["opus"]))):
            with self.subTest(role=role):
                self.cfg["defaults"] = defaults
                self.refused(config.remove_model, "opus", role)
                self.refused(config.remove_provider, "anthropic", role)

    def test_only_the_offered_orchestrator_marks_count(self):
        self.cfg["defaults"].update(orchestrator="astra", role_choices={
            "orchestrator": {"gone": ["high"], "opus": ["high"]}})
        self.refused(config.remove_model, "opus", "orchestrator")

    def test_an_unwritten_group_counts_as_loaded(self):
        del self.cfg["models"]["fable"]     # Opus is first
        self.cfg["defaults"] = {"orchestrator": "astra"}
        self.refused(config.remove_model, "opus", "builder")

    def test_a_provider_taking_every_mark_names_the_first_in_mark_order(self):
        self.cfg["defaults"].update(orchestrator="astra", workers=["opus", "fable"])
        self.refused(config.remove_provider, "anthropic", "builder")

    def test_another_mark_remains_for_each_role(self):
        both = ["opus", "astra"]
        self.cfg["defaults"].update(workers=both, reviewers=both,
                                     role_choices={"orchestrator": {n: ["high"] for n in both}})
        config.remove_model(self.cfg, "opus")
        self.assertNotIn("opus", self.cfg["models"])
        for role in config.ROLE_EFFORTS:
            self.assertEqual(role_choices.names(self.cfg["defaults"], role,
                                                config.offered(self.cfg)), ["astra"])

    def test_empty_groups_stay_empty(self):
        self.cfg["defaults"].update(workers=[], reviewers=[])
        config.remove_model(self.cfg, "astra")
        self.assertEqual(self.cfg["defaults"], dict(orchestrator="opus", workers=[], reviewers=[]))

    def test_one_tick_checks_every_name_on_the_row_before_removing_any(self):
        self.cfg["models"]["other"] = dict(self.cfg["models"]["opus"])
        self.cfg["defaults"].update(orchestrator="other", workers=["opus"])
        before = copy.deepcopy(self.cfg)
        with patch.object(menu, "config_page") as page, \
                patch.object(menu, "_offered", return_value=[]):
            menu.models_page(self.cfg, None)
            rows, _ = page.call_args.args[1]()
            choices, _ = rows[0][2]
            tick = next(act for parts, act, *_ in choices() if parts[1][0] == "Opus 5.5")
            self.assertEqual(tick(), "Opus 5.5 is the only orchestrator marked for new sessions: "
                                    "mark another first")
        self.assertEqual(self.cfg, before)


if __name__ == "__main__":
    unittest.main()
