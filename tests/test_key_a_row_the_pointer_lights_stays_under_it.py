"""On a page `c` opens, a row the pointer lights stays under it, though its key line wraps.

docs/cli-design.md, Keys: "The pointer lights what a click acts on".  At 27×13 on
`config · money`, the keys on `plan not read yet`, the pointer on the last line of a plan's price
lights that plan's row, the key line naming `⏎ open` and wrapping onto a second line; every row
stays on its line, and a click there opens the price's field, the price typed in written to
config.toml.  Black-box on `AK_BIN` over tests/test_key_config_money.py's home, the pointer typed
as the SGR reports a terminal sends (tests/test_key_one_highlight.py's).  This test fails
against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
import test_key_config_money as money_key
from test_key_features_screen import steady
from test_key_one_highlight import click, point


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARowThePointerLightsStaysUnderIt(unittest.TestCase):
    setUp = money_key.ConfigMoney.setUp
    plans = money_key.ConfigMoney.plans
    money = money_key.ConfigMoney.money
    currency = money_key.ConfigMoney.currency

    def test_a_price_wrapping_the_key_line_stays_and_takes_the_click(self):
        self.plans({"anthropic": {"default": None}, "openai": {"default": "plus"}})
        steady(self.term, "› Currency")
        self.term.keys("Down", "Down")
        steady(self.term, "› Anthropic")
        self.term.resize(27, 13)
        shown = steady(self.term, lambda screen: len(screen.splitlines()[1]) == 27
                       and "› Anthropic" in screen).splitlines()
        row = next(number for number, line in enumerate(shown, 1) if line.strip() == "month")
        col = shown[row - 1].index("month") + 1
        self.term.type(point(col, row))
        lit = steady(self.term, lambda screen: "› OpenAI · plus" in screen
                     and "⏎ open" in screen).splitlines()
        # each row's line as it was, but for the `›` that moved to the lit one
        self.assertEqual([line[2:] for line in lit[2:row]], [line[2:] for line in shown[2:row]])
        self.term.type(click(col, row))
        self.term.keys("1", "0", "1", "Enter")
        steady(self.term, "$101 a")
        self.assertEqual(self.currency(), {"paid": {"USD": {"openai": {"plus": 101}}}})


if __name__ == "__main__":
    unittest.main()
