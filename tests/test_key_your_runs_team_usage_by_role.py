"""The team line on `ak models` ends in the total alone when every plan is priced, followed by
one indented line per role that took usage: bar (dropped first on narrow terminals, omitted when
any plan has no price), money and week share (share alone where that role has an unpriced plan).

Black-box: the program `AK_BIN` names over tests/test_key_models_own_tables.py's `used_home`;
judged by the output and exit code.  Fails against /bin/false.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_names_plans_without_a_price import ASCII, PROVIDERS
from test_key_models_own_tables import MODELS, USED_TEAM, WIDE, used_home


def filled(line):
    """Half-cells filled in a UTF-8 bar (`━` = 2, `╸` = 1) on a role line."""
    return 2 * line.count("━") + line.count("╸")


class YourRunsTeamUsageByRole(unittest.TestCase):
    def run_models(self, home, columns=WIDE, env=()):
        akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"], reviewers=["crux"],
                       settings={"money": {"currency": "USD"}}, providers=PROVIDERS)
        done = home.ak("models", env={**ENV, **dict(env), "COLUMNS": str(columns)})
        self.assertEqual(done.code, 0, done.err)
        lines = done.out.splitlines()
        self.assertEqual([line for line in lines if len(line) > columns], [], columns)
        self.assertNotIn("\x1b", done.out)
        return lines

    def test_three_priced_roles_show_total_bars_money_and_share(self):
        with used_home("reviewer") as home:
            wide = self.run_models(home)
            narrow = self.run_models(home, columns=40)
            plain = self.run_models(home, env=ASCII)
        self.assertEqual(wide[:5], [
            f"{USED_TEAM}, $0.67 per merged task",
            "  orchestrating  ━━━━━━╸────  $0.16 · 0.4%",
            "  building       ━━━━━━━━━━━  $0.28 · 0.6%",
            "  reviewing      ━━━━━━━━━──  $0.23 · 0.2%",
            ""])
        self.assertGreater(filled(wide[2]), filled(wide[3]))
        self.assertGreater(filled(wide[3]), filled(wide[1]))
        self.assertEqual(narrow[3:7], [
            "  orchestrating  $0.16 · 0.4%",
            "  building       $0.28 · 0.6%",
            "  reviewing      $0.23 · 0.2%",
            ""])
        self.assertTrue("\n".join(plain).isascii(), plain)
        self.assertEqual(plain[1:4], [
            "  orchestrating  ======-----  USD 0.16, 0.4%",
            "  building       ===========  USD 0.28, 0.6%",
            "  reviewing      =========--  USD 0.23, 0.2%"])

    def test_unpriced_reviewer_drops_total_and_bars_keeping_priced_roles_money(self):
        with used_home("reviewer") as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute("UPDATE meter_readings SET plan = 'team' WHERE account = 'second'")
            wide = self.run_models(home)
        self.assertEqual(wide[:5], [
            USED_TEAM,
            "  orchestrating  $0.16 · 0.4%",
            "  building       $0.28 · 0.6%",
            "  reviewing      0.2%",
            ""])
        self.assertFalse(any(ch in line for line in wide[1:4] for ch in "━╸─"), wide[:4])


if __name__ == "__main__":
    unittest.main()
