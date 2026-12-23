"""A cached subscription belongs to its login even after the accounts list changes."""

import json
import unittest

from fixtures.sandbox import Sandbox
from agentkit import config, logins, menu, orch, usage


def reading(plan, used):
    return {"plan": plan, "meters": [{"name": "weekly", "used": used,
                                     "window_secs": 604800, "resets_at": 136800}]}


class CachedLogin(Sandbox):
    def setUp(self):
        super().setUp()
        self.cfg["providers"] = {
            "openai": {"mode": "subscription"},
            "anthropic": {"mode": "subscription", "accounts": ["default", "spare"]}}
        self.pro = reading("Pro", 100)
        self.plus = reading("Plus", 20)
        self.claude = reading("Max", 50)
        self.spare = reading("Team", 30)

    def save(self, openai):
        snapshot = json.dumps({"fetched_at": 10000, "providers": {
            "openai": openai,
            "anthropic": {**self.spare, "account": "spare",
                          "accounts": {"default": self.claude, "spare": self.spare}}}})
        path = config.STATE / "usage.json"
        path.write_text(snapshot)
        self.addCleanup(lambda: self.assertEqual(path.read_text(), snapshot))

    def test_removing_the_accounts_list_reveals_the_usual_login(self):
        self.save({**self.plus, "account": "second",
                   "accounts": {"default": self.pro, "second": self.plus}})
        self.assertEqual(menu.usage_rows(self.cfg), [
            ("openai", "ChatGPT", self.pro, None),
            ("anthropic", "Claude I", self.claude, "default"),
            ("anthropic", "Claude II", self.spare, "spare")])
        held = usage.held(self.cfg)
        usual = held["openai"]
        self.assertEqual(usual["plan"], "Pro")
        self.assertEqual(usual["meters"][0]["used"], 100)
        self.assertTrue(usual["exhausted"])
        self.assertNotIn("accounts", usual)
        self.assertEqual(held["anthropic"]["account"], "spare")
        self.assertEqual(held["anthropic"]["accounts"]["default"]["plan"], "Max")
        self.assertEqual(usage.plan("openai"), "Pro")
        self.assertEqual(usage.plan("openai", "second"), "Plus")
        self.assertEqual(usage.plan("anthropic"), "Max")
        self.assertEqual(usage.plan("anthropic", "spare"), "Team")
        logins.path().write_text(json.dumps({"openai": {"default": {"plan": "Business"}}}))
        self.assertEqual(usage.plan("openai"), "Pro")

    def test_a_reading_names_the_plan_until_another_login_takes_its_place(self):
        self.pro["plan_at"], self.claude["plan_at"] = 101, 99   # the spare's says no time
        self.save(self.pro)
        login = {"plan": "Business", "replaced_at": 100}
        logins.path().write_text(json.dumps({"openai": {"default": login},
                                             "anthropic": {"default": login, "spare": login}}))
        on = [plan for *_, plan in menu.login_notes(menu.usage_rows(self.cfg))]
        self.assertEqual(on, ["Pro", "Business", "Business"])
        self.assertEqual(on, [usage.plan("openai"), usage.plan("anthropic"),
                              usage.plan("anthropic", "spare")])
        # a refused probe names no plan, so the one read before it stands, and since when
        refused = usage._kept({**self.pro, "plan_at": 101}, {"error": "HTTP 503"}, 200)
        self.assertEqual((refused["plan"], refused["plan_at"]), ("Pro", 101))

    def test_an_absent_default_has_a_place_but_no_reading(self):
        self.save({**self.plus, "account": "second", "accounts": {"second": self.plus}})
        self.assertEqual(menu.usage_rows(self.cfg)[0], ("openai", "ChatGPT", {}, None))
        usual = usage.held(self.cfg)["openai"]
        self.assertEqual(usual["meters"], [])
        self.assertNotIn("plan", usual)
        self.assertIsNone(usage.plan("openai"))
        self.assertEqual(usage.plan("openai", "second"), "Plus")

        self.cfg["providers"]["openai"]["accounts"] = ["default", "second"]
        self.assertEqual(menu.usage_rows(self.cfg)[:2], [
            ("openai", "ChatGPT I", {}, "default"),
            ("openai", "ChatGPT II", self.plus, "second")])
        accounts = usage.held(self.cfg)["openai"]["accounts"]
        self.assertEqual(orch.account_order(self.cfg, "astra", accounts), ["second"])

    def test_a_flat_reading_is_only_the_default(self):
        self.save(self.pro)
        self.cfg["providers"]["openai"]["accounts"] = ["second", "default"]
        self.assertEqual(menu.usage_rows(self.cfg)[:2], [
            ("openai", "ChatGPT I", {}, "second"),
            ("openai", "ChatGPT II", self.pro, "default")])
        self.assertEqual(list(usage.held(self.cfg)["openai"]["accounts"]), ["default"])
        self.assertEqual(usage.plan("openai", "default"), "Pro")
        self.assertIsNone(usage.plan("openai", "second"))


if __name__ == "__main__":
    unittest.main()
