"""ak prices no token at listed prices: `ak usage --json` and `ak models --json` exit 0, print
none of `listed_usd`, `week_listed_usd`, `plan_points`, `plan_listed_usd`, `plan_checks`,
`task_usage`, `capacity_tokens`, `capacity_pairs` or `price_per_1m`, and `ak usage --json` keeps
each login's `plan`.

Black-box: the program `AK_BIN` names runs from outside through tests/fixtures/akbin.py on
tests/fixtures/meters.py's harness.  Fails against /bin/false and on main.
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, meters
from fixtures.akbin import Home
from fixtures.akscreen import ENV

GONE = {"listed_usd", "week_listed_usd", "plan_points", "plan_listed_usd",
        "plan_checks", "task_usage", "capacity_tokens", "capacity_pairs", "price_per_1m"}


def all_keys(value):
    if isinstance(value, dict):
        return set(value).union(*(all_keys(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(all_keys(item) for item in value))
    return set()


class AkPricesNoToken(unittest.TestCase):
    def test_usage_and_models_json_omit_listed_prices_and_keep_plan(self):
        with Home() as home:
            meters.install(home).week("acme", used=40)
            akconfig.write(home, {"anvil": {"harness": "echo", "provider": "acme"}})
            home.write(".agentkit/state/logins.json", {"acme": {"default": {"plan": "Pro"}}})
            usage_done = home.ak("usage", "--json", env=ENV)
            models_done = home.ak("models", "--json", env=ENV)
            self.assertEqual(usage_done.code, 0, usage_done.out + usage_done.err)
            self.assertEqual(models_done.code, 0, models_done.out + models_done.err)
            usage_data = json.loads(usage_done.out)
            models_data = json.loads(models_done.out)
            self.assertEqual(all_keys(usage_data) & GONE, set(), usage_done.out)
            self.assertEqual(all_keys(models_data) & GONE, set(), models_done.out)
            self.assertEqual(usage_data["providers"]["acme"]["plan"], "Pro")


if __name__ == "__main__":
    unittest.main()
