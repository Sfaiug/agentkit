"""A removed model's name stays its own so no session or default takes a replacement for it.

Real config and session files under a throwaway HOME (ChoiceFiles). Offline.
"""

import json
from pathlib import Path
import tomllib
import unittest
from unittest.mock import patch

from test_default_role_choices import A, B, ChoiceFiles
from agentkit import config, menu
from agentkit.role_choices import FIELD, marked

BOTH = {role: A | B for role in config.ROLE_EFFORTS}
LEFT = dict.fromkeys(config.ROLE_EFFORTS, A)


class RoleChoiceRetirement(ChoiceFiles):
    def setUp(self):
        super().setUp()
        kept = config._kept("echo") / f"{config.DEFAULT_ACCOUNT}.json"
        listing = json.loads(kept.read_text())["models"]
        kept.write_text(json.dumps({"models": [
            *listing, {"id": "acme-new", "efforts": ["low", "high"]}]}))
        self.write({**self.marks, "reviewers": ["a", "b"], FIELD: BOTH})

    def _seat(self, name="fix-api", **extra):
        cfg = config.load()
        return config.save_session(cfg, name, "a", ["a", "b"], {
            "reviewers": ["a", "b"], "back_to": "b",
            "continue_with": {"orchestrator": ["b"], "workers": ["b"], "reviewers": ["b"]},
            FIELD: {"orchestrator": B, "executor": A | B, "reviewer": A | B}, **extra})

    def _seat_marks(self, cfg, name="fix-api"):
        seat = config.load_session(cfg, name)
        return seat, {role: marked(cfg, seat, role) for role in config.ROLE_EFFORTS}

    def test_replacement_with_same_label_never_takes_a_removed_model_s_name_or_marks(self):
        self._seat()
        seat_path = config.session_path("fix-api")
        before = seat_path.read_bytes()
        orig = dict(config.load()["models"]["b"])
        other = {**orig, "model": "acme-new"}

        config.save(config.remove_model(config.load(), "b"))
        config.save({**config.load(), "max_runs": 3})      # remembered across settings saves
        added = config.add_model(config.load(), other, "B")
        self.assertEqual(added, "b-2")

        cfg = config.load()
        seat, roles = self._seat_marks(cfg)
        self.assertEqual(roles, {"orchestrator": {}, "executor": A, "reviewer": A})
        self.assertEqual((seat["workers"], seat["reviewers"]), (["a"], ["a"]))
        self.assertNotIn(added, {seat["orchestrator"], seat.get("back_to"),
                                 *seat["workers"], *seat["reviewers"],
                                 *(m for group in seat["continue_with"].values() for m in group)})
        self.assertEqual(self.marked_everywhere(), LEFT)
        self.assertEqual(seat_path.read_bytes(), before)

        # a different harness or login with the same label also passes over the remembered name
        self.assertEqual(config.short_name(cfg, "B", {**orig, "harness": "other"}), "b-3")
        self.assertEqual(config.short_name(cfg, "B", {**orig, "provider": "bolt"}), "b-3")

        # the same model returning gets its old name and every mark back
        returned = config.add_model(config.load(), orig, "B")
        self.assertEqual(returned, "b")
        cfg = config.load()
        self.assertNotIn(config.REMOVED_MODELS, tomllib.loads(self.path.read_text()))
        seat, roles = self._seat_marks(cfg)
        self.assertEqual(roles, {"orchestrator": B, "executor": A | B, "reviewer": A | B})
        self.assertEqual((seat["workers"], seat["reviewers"], seat["back_to"]),
                         (["a", "b"], ["a", "b"], "b"))
        self.assertEqual(seat_path.read_bytes(), before)
        # new sessions' marks passed to the models left when it went, and stay there in every role
        self.assertEqual(self.marked_everywhere(), LEFT)
        self.assertEqual(self.reopened()["defaults"][FIELD], {**BOTH, "orchestrator": A})

    def test_an_orchestrator_removed_and_added_again_is_drawn_only_once_ticked_again(self):
        self.write({"orchestrator": "a", "workers": ["a"], FIELD: {"orchestrator": A | B}})
        entry = config.load()["models"]["b"]
        config.save(config.remove_model(config.load(), "b"))
        self.assertEqual(config.add_model(config.load(), entry, "B"), "b")
        self.assertEqual(self.reopened("orchestrator"), A)
        # a file whose every tick names a model gone keeps no empty table after a save
        self.write({"orchestrator": "a", "workers": ["a"], FIELD: {"orchestrator": {"gone": ["high"]}}})
        config.save({**config.load(), "max_runs": 3})
        self.assertNotIn(FIELD, self.reopened()["defaults"])
        self.assertEqual(self.reopened("orchestrator"), {"a": ["high"]})

    def test_two_logins_of_one_model_return_in_the_other_order_each_to_its_own_name(self):
        acme_b = dict(self.cfg["models"]["b"])
        bolt_b = {**acme_b, "provider": "bolt"}
        models = {**self.cfg["models"], "b-2": bolt_b}
        self.write({**self.marks, "reviewers": ["a", "b", "b-2"]},
                   providers={"acme": {}, "bolt": {}}, models=models)
        cfg = config.load()
        config.save_session(cfg, "on-acme", "a", ["a", "b"], {FIELD: {"orchestrator": B}})
        config.save_session(cfg, "on-bolt", "a", ["a", "b-2"],
                            {FIELD: {"orchestrator": {"b-2": B["b"]}}})

        config.save(config.remove_model(config.load(), "b", "b-2"))
        self.assertEqual(config.short_name(config.load(), "B", {**acme_b, "provider": "zeta"}), "b-3")

        # return in the opposite order: bolt first, then acme
        cfg = config.load()
        first = config.short_name(cfg, "B", bolt_b)
        self.assertEqual(first, "b-2")
        cfg["models"][first] = bolt_b
        config.save(cfg)
        self.assertEqual(self._seat_marks(config.load(), "on-bolt")[1]["orchestrator"],
                         {"b-2": B["b"]})
        self.assertEqual(self._seat_marks(config.load(), "on-acme")[1]["orchestrator"],
                         {"a": ["high"]})

        cfg = config.load()
        second = config.short_name(cfg, "B", acme_b)
        self.assertEqual(second, "b")
        cfg["models"][second] = acme_b
        config.save(cfg)
        self.assertEqual(self._seat_marks(config.load(), "on-acme")[1]["orchestrator"], B)
        self.assertNotIn(config.REMOVED_MODELS, tomllib.loads(self.path.read_text()))

    def test_failed_last_replace_changes_neither_config_nor_session_and_legacy_loads(self):
        # legacy session with no efforts map and a sole worker on b: even fallback writes nothing
        seat_path = config.session_path("fix-api")
        seat_path.parent.mkdir(parents=True, exist_ok=True)
        seat_path.write_text(json.dumps({
            "orchestrator": "b", "workers": ["b"], "back_to": "b", FIELD: {"orchestrator": B}}))
        real_replace = Path.replace

        def fail_config(src, dst):
            if dst == self.path:
                raise OSError("disk full")
            return real_replace(src, dst)

        cfg_before, seat_before = self.path.read_bytes(), seat_path.read_bytes()
        with patch.object(Path, "replace", fail_config):
            with self.assertRaises(OSError):
                config.save(config.remove_model(config.load(), "b"))
        self.assertEqual((self.path.read_bytes(), seat_path.read_bytes()), (cfg_before, seat_before))

        # removing b then failing while adding its replacement also changes neither file
        config.save(config.remove_model(config.load(), "b"))
        cfg_before, seat_before = self.path.read_bytes(), seat_path.read_bytes()
        other = {**self.cfg["models"]["b"], "model": "acme-new"}
        with patch.object(Path, "replace", fail_config):
            with self.assertRaises(OSError):
                config.add_model(config.load(), other, "B")
        self.assertEqual((self.path.read_bytes(), seat_path.read_bytes()), (cfg_before, seat_before))

        # an older config.toml holding [defaults.removed_choices] loads and seeds removed_models
        self.write({"orchestrator": "a", "workers": ["a"], "reviewers": ["a"], FIELD: BOTH,
                    "removed_choices": {"b": ["acme", "echo", "acme-b"]}},
                   models={n: e for n, e in self.cfg["models"].items() if n != "b"})
        self.assertEqual(config.add_model(config.load(), other, "B"), "b-2")
        self.assertEqual(self.marked_everywhere(), LEFT)
        stored = tomllib.loads(self.path.read_text())
        self.assertNotIn("removed_choices", stored["defaults"])
        self.assertEqual(stored[config.REMOVED_MODELS], {"b": ["acme", "echo", "acme-b"]})

    def test_re_adding_a_subscription_passes_over_its_removed_model_name_and_updates_usage_model(self):
        self.write({"orchestrator": "opus", "workers": ["opus"]},
                   providers={"anthropic": {}, "xai": {}, "meta": {"usage_model": "spark"}},
                   models={"opus": dict(harness="claude", model="claude-opus-5-5", effort="high",
                                        provider="anthropic"),
                           "grok": dict(harness="grokbuild", model="grok-4.7", effort="high",
                                        provider="xai"),
                           "spark": dict(harness="muse", model="muse-spark-1.3-contributor",
                                         effort="high", provider="meta")})
        config.save_session(config.load(), "fix-api", "opus", ["opus", "grok"],
                            {"reviewers": ["opus", "grok"], "back_to": "grok"})
        config.save(config.remove_provider(config.load(), "xai"))
        config.save(config.remove_provider(config.load(), "meta"))

        def re_add(row_text, offered):
            cfg = config.load()
            key = lambda _t, body, places, *_a, **_k: (
                "enter", next(p[0] for l, p in places.items() if row_text in body[l]), None, 0)
            with patch.object(menu, "matrix_key", side_effect=key), \
                 patch.object(menu, "_adapter_verbs", return_value=""), \
                 patch.object(config, "harness_present", return_value=True), \
                 patch.object(menu, "_saving", side_effect=lambda work, _doing: work()), \
                 patch.object(menu, "_offered", return_value=[offered]):
                self.assertEqual(menu.config_add_provider(cfg, None), "")

        re_add("Grok", {"id": "grok-5", "label": "Grok 5", "efforts": ["low", "high"]})
        re_add("Muse", {"id": "muse-spark-2", "label": "Spark 2", "efforts": ["low", "high"]})
        cfg = config.load()
        self.assertEqual(cfg["models"]["grok-2"]["model"], "grok-5")
        self.assertEqual((cfg["models"]["spark-2"]["model"], cfg["providers"]["meta"]["usage_model"]),
                         ("muse-spark-2", "spark-2"))
        seat = config.load_session(cfg, "fix-api")
        self.assertNotIn("grok-2", [*seat["workers"], *seat["reviewers"], seat.get("back_to")])
        self.assertEqual(cfg[config.REMOVED_MODELS]["grok"], ["xai", "grokbuild", "grok-4.7"])


if __name__ == "__main__":
    unittest.main()
