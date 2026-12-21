"""A switch (config._switch) refuses a quoted "true" or "yes", or a number too long for decimal,
alone or in an array or table, by its key's name: never on, never a ValueError no screen catches."""

from pathlib import Path
import sys
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config

LONG = "0x" + "f" * 4096


class SwitchRefusesAnyOtherValueByItsKey(unittest.TestCase):
    def test_each_switch_refuses_by_its_key(self):
        for read in (config.continue_safety_pause, config.remote_control):
            for value in ('"true"', '"yes"', LONG, f"[{LONG}]", f"{{value = {LONG}}}"):
                with self.subTest(read.__name__, value=value[:8]), self.assertRaisesRegex(
                        config.Error, f"{read.__name__} must be true or false"):
                    read(tomllib.loads(f"{read.__name__} = {value}"))


if __name__ == "__main__":
    unittest.main()
