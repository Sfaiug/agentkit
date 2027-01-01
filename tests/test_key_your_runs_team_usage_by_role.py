"""The team's first line on `ak models` ends in its total, a share of a week where a plan has no
price, and its second says each role's part of it: a bar of its share (dropped first on narrow
terminals, omitted when any plan has no price) and money (the share alone where that role has an
unpriced plan).

Black-box: the program `AK_BIN` names over tests/test_key_models_own_tables.py's `used_home`;
judged by the output and exit code.  Fails against /bin/false.
"""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_names_plans_without_a_price import ASCII, PROVIDERS
from test_key_models_own_tables import MODELS, USED_TEAM, WIDE, used_home


def filled(part):
    """Half-cells filled in a UTF-8 bar (`━` = 2, `╸` = 1) of a role's part of the line."""
    return 2 * part.count("━") + part.count("╸")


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

    def test_three_priced_roles_show_total_bars_and_money(self):
        with used_home("reviewer") as home:
            wide = self.run_models(home)
            narrow = self.run_models(home, columns=34)
            plain = self.run_models(home, env=ASCII)
        self.assertEqual(wide[:3], [
            f"{USED_TEAM} $0.67 a merged task",
            "  orchestrating  ━━━╸──────────    $0.16  building       ━━━━━━────────    $0.28  "
            "reviewing      ━━━━━─────────    $0.23",
            ""])
        orchestrating, building, reviewing = map(filled, re.split("building|reviewing", wide[1]))
        self.assertGreater(building, reviewing)
        self.assertGreater(reviewing, orchestrating)
        self.assertEqual(narrow[4:7], [
            "  orchestrating $0.16",
            "  building $0.28   reviewing $0.23",
            ""])
        self.assertTrue("\n".join(plain).isascii(), plain)
        self.assertEqual(plain[1:3], [
            "  orchestrating  ===----------  USD 0.16  building       =====--------  USD 0.28  "
            "reviewing      ====---------  USD 0.23",
            ""])

    def test_a_missing_role_keeps_the_other_shares_exact(self):
        with used_home() as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute("UPDATE meter_readings SET used = 11 WHERE used = 12")
            line = self.run_models(home, columns=117)[1]
        # 3/4 of 26 half-cells is exactly 19.5, rounding to 20.
        self.assertEqual(list(map(filled, re.split("building|reviewing", line))), [6, 20, 0])

    def test_unpriced_reviewer_leaves_shares_and_no_bars_keeping_priced_roles_money(self):
        with used_home("reviewer") as home:
            with closing(sqlite3.connect(home.path / ".agentkit/history.db")) as db, db:
                db.execute("UPDATE meter_readings SET plan = 'team' WHERE account = 'second'")
            wide = self.run_models(home)
        self.assertEqual(wide[:3], [
            f"{USED_TEAM} 1.2% a merged task",
            "  orchestrating $0.16   building $0.28   reviewing 0.2%",
            ""])


if __name__ == "__main__":
    unittest.main()
