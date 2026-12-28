"""A provider's price stops usage and points to the price per plan."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import Home
from test_key_config_error_exit import BASE


class PriceOnProvider(unittest.TestCase):
    def test_a_price_on_a_provider_is_refused(self):
        with Home() as home:
            path = home.write(".agentkit/config.toml", BASE + "price = 150\n")
            done = home.ak("usage")
            self.assertEqual(done.code, 2, done.err)
            self.assertEqual(done.err, f"ak usage: {path}: remove price from [providers.acme]. "
                                       "A price is kept per plan on config · subscriptions.\n")


if __name__ == "__main__":
    unittest.main()
