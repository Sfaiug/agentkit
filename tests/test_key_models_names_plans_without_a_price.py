"""Where a line of `ak models` leaves an amount out because a plan it drew on has no price in the
config's currency, one line under the tables names each such plan once, company first, and
where its price is taken (`(c, Subscriptions)`), folded on a narrow terminal and in ASCII
separators without UTF-8.  Once every plan drawn has a price, as under `[money.paid]`, nothing
stands under the tables and each row shows its amount.

Black-box: the program `AK_BIN` names, set up as tests/test_key_models_own_tables.py sets it up,
judged by the output and exit code.  Fails against /bin/false.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_own_tables import MODELS, USED_TEAM, WIDE, used_home

ASCII = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
PROVIDERS = {"anthropic": {"mode": "subscription", "accounts": ["default"]},
             "openai": {"mode": "subscription", "accounts": ["default", "second"]}}


class ModelsNamesPlansWithoutAPrice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # nova orchestrating on Max 20x (€180), bolt building on ChatGPT Pro (no euro price),
        # crux reviewing on its €429 plan
        cls.home = used_home("reviewer")
        cls.addClassCleanup(cls.home.close)

    def shown(self, money, columns=WIDE, env=()):
        """`ak models`'s lines on `columns` cells with `[money]` set to `money`."""
        akconfig.write(self.home, MODELS, orchestrator="nova", workers=["bolt"],
                       reviewers=["crux"], settings={"money": money}, providers=PROVIDERS)
        done = self.home.ak("models", env={**ENV, **dict(env), "COLUMNS": str(columns)})
        self.assertEqual(done.code, 0, done.err)
        lines = done.out.splitlines()
        self.assertEqual([line for line in lines if len(line) > columns], [], columns)
        self.assertNotIn("\x1b", done.out)
        return lines

    def test_the_note_names_only_the_builder_s_unpriced_plan_and_folds_and_takes_ascii(self):
        wide = self.shown({"currency": "EUR"})
        builder = next(line for line in wide if line.startswith("  ■ Bolt 3 "))
        reviewer = next(line for line in wide if line.startswith("  ■ Crux 2[ "))
        self.assertTrue(builder.endswith("  0.6%"), builder)
        self.assertTrue(reviewer.endswith("  €0.20"), reviewer)
        self.assertEqual(wide[wide.index(reviewer) + 1:], [
            "", "  no amount: no price in euros for OpenAI · pro (c, Subscriptions)"])
        narrow = self.shown({"currency": "EUR"}, columns=40)
        self.assertEqual(narrow[-3:], [
            "", "  no amount: no price in euros for", "  OpenAI · pro (c, Subscriptions)"])
        # without UTF-8 it uses ASCII separators
        ascii_lines = self.shown({"currency": "EUR"}, env=ASCII)
        self.assertTrue("\n".join(ascii_lines).isascii(), ascii_lines)
        self.assertEqual(ascii_lines[-1],
                         "  no amount: no price in euros for OpenAI - pro (c, Subscriptions)")

    def test_pounds_head_each_table_and_only_priced_roles_show_money(self):
        paid = {"currency": "GBP", "paid": {"GBP": {"openai": {"pro": 180}}}}
        wide = self.shown(paid)
        self.assertEqual([line.split()[-1] for line in wide if "  tasks  " in line], ["£"] * 3)
        self.assertEqual([line.split()[-1] for line in wide if line.startswith(("  ●", "  ■"))],
                         ["0.4%", "£0.25", "0.2%"])
        self.assertIn("  ■ Bolt 3         max       100%  £0.25", self.shown(paid, columns=40))

    def test_a_price_under_money_paid_drops_the_part_and_shows_the_builder_s_amount(self):
        wide = self.shown({"currency": "EUR", "paid": {"EUR": {"openai": {"pro": 180}}}})
        builder = next(line for line in wide if line.startswith("  ■ Bolt 3 "))
        self.assertTrue(builder.endswith("  €0.25"), builder)
        self.assertEqual([" ".join(line.split()) for line in wide[:2]], [
            "Your team 20 tasks 100% merged 1.9 h of work and €0.60 a merged task",
            "orchestrating ━━━╸────────── €0.15 building ━━━━━━──────── €0.25 "
            "reviewing ━━━━╸───────── €0.20"])
        self.assertTrue(wide[-1].startswith("  ■ Crux 2[ "), wide)


if __name__ == "__main__":
    unittest.main()
