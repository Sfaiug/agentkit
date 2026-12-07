"""On a page `c` opens, a row the pointer lights stays under it, though its key line wraps.

docs/cli-design.md, Keys: "The pointer lights what a click acts on".  At 27×13 on
`config · money`, the keys on `plan not read yet`, the pointer on the last line of a plan's price
lights that plan's row, the key line naming `⏎ open` and wrapping onto a second line; every row
stays on its line, and a click there opens the price's field, the price typed in written to
config.toml.  At 23×19 without UTF-8 on `config · models`, a click on `Claude Code` opens its
list, the key line wrapping onto four lines, and the page stays on the screen: a click on
`Opus 4.6` there takes it in beside `Fable 5.1`.  Black-box on `AK_BIN` over
tests/test_key_config_money.py's home and faked harnesses (tests/fixtures/fakeadapter.py), the
pointer typed as the SGR reports a terminal sends (tests/test_key_one_highlight.py's).  This
test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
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


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AListAClickOpensStaysOnTheScreen(unittest.TestCase):
    def test_a_choice_clicked_in_a_list_a_click_opened_is_taken(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "\n".join(
            f"claude-{model}\t{label}\tlow medium high xhigh max" for model, label in (
                ("fable-5-1", "Fable 5.1"), ("opus-4-6", "Opus 4.6"),
                ("sonnet-4-6", "Sonnet 4.6"), ("haiku-4-5", "Haiku 4.5"))))
        akconfig.write(home, {"fable": "claude", "astra": "codex"})
        term = Terminal(home, env={"NO_COLOR": "1", "LANG": "C", "LC_ALL": ""})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        steady(term, "esc leave")
        term.keys("c")
        steady(term, "> Fable 5.1")
        term.keys("Down", "Down")
        steady(term, "> Models")
        term.keys("Enter")
        steady(term, "> Claude Code")
        term.resize(23, 19)
        shown = steady(term, lambda screen: "> Claude Code" in screen
                       and len(screen.splitlines()[1]) == 23).splitlines()
        term.type(click(3, next(number for number, line in enumerate(shown, 1)
                                if line.startswith("> Claude Code"))))
        opened = steady(term, lambda screen: "enter close" in screen
                        and "- Opus 4.6" in screen).splitlines()
        self.assertTrue(opened[0].startswith("agentkit"), opened)   # the header on its row
        term.type(click(5, next(number for number, line in enumerate(opened, 1)
                                if "- Opus 4.6" in line)))
        steady(term, "# Opus 4.6")
        self.assertLessEqual({"claude-fable-5-1", "claude-opus-4-6"},
                             {entry["model"] for entry in akconfig.read(home)["models"].values()})


if __name__ == "__main__":
    unittest.main()
