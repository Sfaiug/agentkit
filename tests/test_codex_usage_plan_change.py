"""A new plan comes with the account's meters, even when its login hasn't changed."""

import json
import tomllib
import unittest

from fixtures.akbin import REPO, Home


class PlanChange(unittest.TestCase):
    def test_usage_names_the_current_tier_only_when_reported(self):
        home = Home()
        self.addCleanup(home.close)
        home.write(".codex-second/auth.json", {"tokens": {"access_token": "dummy",
                                                          "account_id": "acme"}})
        home.fake("curl", '#!/bin/sh\ncat "$HOME/usage"\nprintf "\\n200"\n')
        meter = {"primary_window": {"used_percent": 42, "reset_at": 4102444800}}
        named = ("plus", "promax", "prolite", "free", "free_workspace", "new_tier")
        for tier in (*named, None, 1, [], "", "  ", "unknown", "bad tier", "pro\n"):
            with self.subTest(tier=tier):
                body = {} if tier is None else {"plan_type": tier}
                home.write("usage", {**body, "rate_limit": meter})
                done = home.run("bash", str(REPO / "adapters/codex.sh"), "usage",
                                env={"AGENTKIT_ACCOUNT": "second"})
                self.assertEqual(done.code, 0, done.err)
                data = json.loads(done.out)
                self.assertEqual(data["meters"][0]["used"], 42)
                if tier in named:
                    self.assertEqual(data.get("plan"), tier)
                else:
                    self.assertNotIn("plan", data)

    def test_an_explicitly_free_plan_costs_nothing(self):
        manifest = tomllib.loads((REPO / "adapters/codex.toml").read_text())
        for table in ("plans", "plans_eur"):
            for tier in ("free", "free_workspace"):
                self.assertEqual(manifest[table].get(tier), 0)


if __name__ == "__main__":
    unittest.main()
