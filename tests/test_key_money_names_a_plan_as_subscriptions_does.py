"""`config · money` and `ak models`'s unpriced-plan note name each plan as `Subscriptions` does:
the `plan_name` of the harness that signs the provider's logins in (`adapters/claude.toml`
`[plan_names]`), or `login-end`'s own word where there is none.  What is kept and priced stays
`login-end`'s word: typing a price on `Anthropic · ULTRA` keeps it under
`[money.paid.USD.anthropic]` as `"max 20x"`, and the row reads `your price`.

The owner, 10 Nov 2026: "Rename 20x max to ULTRA."  Black-box: `AK_BIN`'s menu in a terminal
(tests/fixtures/akterm.py) via tests/test_key_config_money.py's `ConfigMoney` helpers, and
`ak models` via tests/test_key_models_own_tables.py's `used_home`.  Fails against `/bin/false`.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akboards import ENV
import test_key_config_money as config_money
from test_key_config_money import page, shows
from test_key_models_names_plans_without_a_price import PROVIDERS
from test_key_models_own_tables import MODELS, NOTE, WIDE, used_home


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MoneyNamesAPlanAsSubscriptionsDoes(unittest.TestCase):
    setUp = config_money.ConfigMoney.setUp
    money = config_money.ConfigMoney.money
    currency = config_money.ConfigMoney.currency
    plans = config_money.ConfigMoney.plans

    def test_money_names_max_20x_ultra_and_keeps_its_price_under_max_20x(self):
        self.plans({"anthropic": {"default": "max 20x", "second": "pro"}})
        shown = self.term.wait(page(("Currency", "$ US dollars"),
                                    ("VAT", "none"),
                                    ("Anthropic · ULTRA", "$200 a month"),
                                    ("Anthropic · pro", "$20 a month"),
                                    ("OpenAI", "plan not read yet"),
                                    ("In all", "$220 a month · 1 login not counted")))
        self.assertNotIn("20x", shown)
        self.term.keys("Down", "Down", "Enter")
        self.term.wait(shows(r"    a month · empty: the list price", r"  ⏎ save   esc back"))
        self.term.type("175.50")
        self.term.keys("Enter")
        after = self.term.wait(shows(r"› Anthropic · ULTRA +\$175\.50 a month · your price",
                                     r"  Anthropic · pro +\$20 a month",
                                     r"  In all +\$195\.50 a month · 1 login not counted"))
        self.assertNotIn("20x", after)
        self.assertEqual(self.currency(), {"paid": {"USD": {"anthropic": {"max 20x": 175.5}}}})


class ModelsNoteNamesAPlanAsMoneyDoes(unittest.TestCase):
    def test_unpriced_note_names_max_20x_as_ultra(self):
        home = used_home("reviewer")
        self.addCleanup(home.close)
        manifest = Path(home.env["AGENTKIT_ADAPTER_DIR"]) / "claude.toml"
        # Drop the euro price of `max 20x`, keeping the shipped `[plan_names]`, so `ak models`
        # names it in its unpriced-plan note.
        before = manifest.read_text()
        after = before.replace('"max 20x" = 180\n', "")
        self.assertNotEqual(after, before)
        manifest.write_text(after)
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                       settings={"money": {"currency": "EUR"}}, providers=PROVIDERS)
        done = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
        self.assertEqual(done.code, 0, done.err)
        self.assertNotIn("20x", done.out)
        lines = done.out.splitlines()
        self.assertEqual(lines[lines.index(NOTE[0]) - 1:], [
            "", *NOTE,
            "no amount: no price in euros for Anthropic · ULTRA, OpenAI · pro (c, Money)"])


if __name__ == "__main__":
    unittest.main()
