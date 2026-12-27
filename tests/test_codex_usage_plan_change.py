"""A new plan comes with the account's meters, even when its login hasn't changed."""

import json
import sys
import tomllib
import unittest

from fixtures.akbin import REPO, Home

sys.path.insert(0, str(REPO))
from agentkit import config, money, usage  # noqa: E402

OMITTED = object()
METERS = {
    "primary_window": {"used_percent": 42, "reset_at": 4102444800, "limit_window_seconds": 18000},
    "secondary_window": {"used_percent": 17, "reset_at": 4102531200, "limit_window_seconds": 604800},
}
CREDITS = {"has_credits": True, "overage_limit_reached": False, "balance": "12.5"}
FAKE_CURL = (
    '#!/bin/sh\n'
    'printf "1\\n" >>"$HOME/curl-calls"\n'
    'cat "$HOME/usage"\n'
    'printf "\\n%s" "$(cat "$HOME/http-code")"\n'
    'exit "$(cat "$HOME/curl-exit")"\n'
)


class PlanChange(unittest.TestCase):
    def _usage_home(self):
        home = Home()
        self.addCleanup(home.close)
        home.write(".codex-second/auth.json", {"tokens": {"access_token": "dummy",
                                                          "account_id": "acme"}})
        home.write("http-code", "200")
        home.write("curl-exit", "0")
        home.fake("curl", FAKE_CURL)
        return home

    def _run_usage(self, home, body, *, http_code="200", curl_exit=0):
        home.write("http-code", str(http_code))
        home.write("curl-exit", str(curl_exit))
        home.write("usage", body)
        (home.path / "curl-calls").unlink(missing_ok=True)
        done = home.run("bash", str(REPO / "adapters/codex.sh"), "usage",
                        env={"AGENTKIT_ACCOUNT": "second"})
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual((home.path / "curl-calls").read_text().splitlines(), ["1"])
        return json.loads(done.out)

    def test_usage_names_the_current_tier_only_when_reported(self):
        home = self._usage_home()
        meter = {"primary_window": {"used_percent": 42, "reset_at": 4102444800}}
        named = ("plus", "promax", "prolite", "free", "free_workspace", "new_tier")
        ignored = (OMITTED, 1, True, False, [], {}, "", "  ", "unknown", "bad tier", "pro\n", "Plus")
        for tier in (*named, None, *ignored):
            with self.subTest(tier=tier):
                extra = {} if tier is OMITTED else {"plan_type": tier}
                data = self._run_usage(home, {**extra, "rate_limit": meter})
                self.assertIsNone(data["error"])
                self.assertEqual(data["meters"], [{"name": "primary_window", "used": 42,
                                                   "resets_at": 4102444800,
                                                   "window_secs": 604800}])
                self.assertNotIn("credits", data)
                if tier in named:
                    self.assertEqual(data.get("plan"), tier)
                elif tier is None:
                    self.assertIn("plan", data)
                    self.assertIsNone(data["plan"])
                else:
                    self.assertNotIn("plan", data)

    def _assert_populated(self, data):
        self.assertIsNone(data["error"])
        self.assertEqual([(m["name"], m["used"], m["window_secs"]) for m in data["meters"]],
                         [("primary_window", 42, 18000), ("secondary_window", 17, 604800)])
        self.assertEqual([m["resets_at"] for m in data["meters"]], [4102444800, 4102531200])
        self.assertEqual(data["credits"], 12.5)

    def test_null_clears_the_plan_while_omission_keeps_it(self):
        home = self._usage_home()
        cached = self._run_usage(home, {"plan_type": "promax", "rate_limit": METERS,
                                        "credits": CREDITS})
        cached["fetched_at"] = 1000
        self.assertEqual(cached["plan"], "promax")
        self._assert_populated(cached)

        for label, body, http_code, curl_exit in (
            ("omitted", {"rate_limit": METERS, "credits": CREDITS}, "200", 0),
            ("unknown", {"plan_type": "unknown", "rate_limit": METERS}, "200", 0),
            ("invalid string", {"plan_type": "bad tier", "rate_limit": METERS}, "200", 0),
            ("malformed type", {"plan_type": 123, "rate_limit": METERS}, "200", 0),
            ("null body", "null", "200", 0),
            ("http error", {"plan_type": None, "rate_limit": METERS}, "500", 0),
            ("partial transfer", {"plan_type": None, "rate_limit": METERS}, "200", 18),
            ("unparsable body", "{bad json", "200", 0),
        ):
            with self.subTest(case=label):
                fresh = self._run_usage(home, body, http_code=http_code, curl_exit=curl_exit)
                self.assertNotIn("plan", fresh)
                if label in ("http error", "partial transfer", "unparsable body"):
                    self.assertTrue(fresh["error"])
                    self.assertEqual(fresh["meters"], [])
                kept = usage._kept(cached, fresh, 1060)
                self.assertEqual(kept["plan"], "promax")
                if label == "omitted":
                    self._assert_populated(fresh)
                    self._assert_populated(kept)

        cleared = self._run_usage(home, {"plan_type": None, "rate_limit": METERS,
                                         "credits": CREDITS})
        self.assertIn("plan", cleared)
        self.assertIsNone(cleared["plan"])
        self._assert_populated(cleared)
        kept = usage._kept(cached, cleared, 1060)
        self.assertIn("plan", kept)
        self.assertIsNone(kept["plan"])
        self._assert_populated(kept)

    def test_an_explicitly_free_plan_costs_nothing(self):
        manifest = tomllib.loads((REPO / "adapters/codex.toml").read_text())
        for table in ("plans", "plans_eur"):
            for tier in ("free", "free_workspace"):
                self.assertEqual(manifest[table].get(tier), 0)

    def test_a_login_refused_as_unpaid_costs_nothing_whichever_it_is_of(self):
        cfg = config.shipped()
        plan = usage.plan_on({"unpaid_at": 1060}, "Google AI Ultra", None)
        self.assertEqual({(provider, paid): money.price(cfg, provider, plan, paid)
                          for provider in cfg["providers"] for paid in money.TABLES},
                         {(provider, paid): 0 for provider in cfg["providers"]
                          for paid in money.TABLES})


if __name__ == "__main__":
    unittest.main()
