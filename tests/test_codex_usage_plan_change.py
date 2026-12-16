"""A new plan comes with the account's meters, even when its login hasn't changed."""

import json
import sys
import tomllib
import unittest

from fixtures.akbin import REPO, Home

sys.path.insert(0, str(REPO))
from agentkit import usage  # noqa: E402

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
)


class PlanChange(unittest.TestCase):
    def _usage_home(self):
        home = Home()
        self.addCleanup(home.close)
        home.write(".codex-second/auth.json", {"tokens": {"access_token": "dummy",
                                                          "account_id": "acme"}})
        home.write("http-code", "200")
        home.fake("curl", FAKE_CURL)
        return home

    def _run_usage(self, home, body, *, http_code="200"):
        home.write("http-code", str(http_code))
        home.write("usage", body)
        (home.path / "curl-calls").unlink(missing_ok=True)
        done = home.run("bash", str(REPO / "adapters/codex.sh"), "usage",
                        env={"AGENTKIT_ACCOUNT": "second"})
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual((home.path / "curl-calls").read_text().splitlines(), ["1"])
        return json.loads(done.out)

    def test_usage_names_the_current_tier_only_when_reported(self):
        home = self._usage_home()
        named = ("plus", "promax", "prolite", "free", "free_workspace", "new_tier")
        ignored = (OMITTED, 1, True, False, [], {}, "", "  ", "unknown", "bad tier", "pro\n", "Plus")
        for tier in (*named, None, *ignored):
            with self.subTest(tier=tier):
                extra = {} if tier is OMITTED else {"plan_type": tier}
                data = self._run_usage(home, {**extra, "rate_limit": METERS, "credits": CREDITS})
                self.assertIsNone(data["error"])
                self.assertEqual([(m["name"], m["used"], m["window_secs"]) for m in data["meters"]],
                                 [("primary_window", 42, 18000), ("secondary_window", 17, 604800)])
                self.assertEqual(data["credits"], 12.5)
                if tier in named:
                    self.assertEqual(data.get("plan"), tier)
                elif tier is None:
                    self.assertIn("plan", data)
                    self.assertIsNone(data["plan"])
                else:
                    self.assertNotIn("plan", data)

    def test_null_clears_the_plan_while_omission_keeps_it(self):
        home = self._usage_home()
        cached = self._run_usage(home, {"plan_type": "promax", "rate_limit": METERS,
                                        "credits": CREDITS})
        cached["fetched_at"] = 1000
        self.assertEqual(cached["plan"], "promax")

        for label, body, http_code in (
            ("omitted", {"rate_limit": METERS, "credits": CREDITS}, "200"),
            ("unknown", {"plan_type": "unknown", "rate_limit": METERS}, "200"),
            ("invalid string", {"plan_type": "bad tier", "rate_limit": METERS}, "200"),
            ("malformed type", {"plan_type": 123, "rate_limit": METERS}, "200"),
            ("null body", "null", "200"),
            ("http error", {"plan_type": None, "rate_limit": METERS}, "500"),
            ("unparsable body", "{bad json", "200"),
        ):
            with self.subTest(case=label):
                fresh = self._run_usage(home, body, http_code=http_code)
                self.assertNotIn("plan", fresh)
                if label in ("http error", "unparsable body"):
                    self.assertTrue(fresh["error"])
                    self.assertEqual(fresh["meters"], [])
                kept = usage._kept(cached, fresh, 1060)
                self.assertEqual(kept["plan"], "promax")
                if label == "omitted":
                    self.assertEqual(kept["credits"], 12.5)
                    self.assertEqual([m["used"] for m in kept["meters"]], [42, 17])

        cleared = self._run_usage(home, {"plan_type": None, "rate_limit": METERS,
                                         "credits": CREDITS})
        self.assertIn("plan", cleared)
        self.assertIsNone(cleared["plan"])
        self.assertEqual(cleared["credits"], 12.5)
        self.assertEqual([m["used"] for m in cleared["meters"]], [42, 17])
        kept = usage._kept(cached, cleared, 1060)
        self.assertIn("plan", kept)
        self.assertIsNone(kept["plan"])
        self.assertEqual(kept["credits"], 12.5)
        self.assertEqual([m["used"] for m in kept["meters"]], [42, 17])

    def test_an_explicitly_free_plan_costs_nothing(self):
        manifest = tomllib.loads((REPO / "adapters/codex.toml").read_text())
        for table in ("plans", "plans_eur"):
            for tier in ("free", "free_workspace"):
                self.assertEqual(manifest[table].get(tier), 0)


if __name__ == "__main__":
    unittest.main()
