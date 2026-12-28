"""A price by login stops the config loading and points to the price per plan."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_key_config_error_exit import BASE


class PriceByLogin(unittest.TestCase):
    def test_a_price_by_login_is_refused(self):
        with Home() as home:
            home.write(".agentkit/config.toml", BASE + "price = { default = 100 }\n")
            for env, page in (({}, "config · subscriptions"),
                              ({"PYTHONIOENCODING": "cp932"}, "config > subscriptions"),
                              ({"PYTHONIOENCODING": "iso8859-5"}, "config > subscriptions"),
                              ({"LC_ALL": "C", "PYTHONUTF8": "0"}, "config > subscriptions")):
                done = home.ak("models", "--json", env=env)
                self.assertEqual(done.code, 2, done.err)
                self.assertIn("per plan", done.err)
                self.assertIn(page, done.err)


if __name__ == "__main__":
    unittest.main()
