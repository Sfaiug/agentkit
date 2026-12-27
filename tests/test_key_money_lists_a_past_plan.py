"""`config · money` lists each plan the tables' 30-day window ran on (`ak models --json`'s
`money.month`) that no login holds now, under the plans held, with `no login now` where a held
plan counts its logins.  Enter takes what was paid a month for it, kept under `[money.paid]` and
shown as `your price`; `In all` counts it in neither its sum nor its `not counted`, and a plan
read only before the 30-day window has no row.

The owner, 24 Nov 2026: "all spend we do shall flow in the calcualtion".  Black-box: `AK_BIN`'s
menu in a terminal (tests/fixtures/akterm.py), NO_COLOR, tests/fixtures/fakeadapter.py's harness,
and the login's probe readings written into history.db.  Fails against `/bin/false`.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_config_money import page, shows
from test_key_models_json_week_meters import TABLES

HOUR, DAY = 3600, 86400


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MoneyListsAPastPlan(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, codex="pass")

    def open_money(self, pro_days_ago):
        """`config · money` opened on a Home whose one login is on `promax` now and has two probe
        readings on `pro` `pro_days_ago` days ago."""
        now = time.time()
        week = {"name": "weekly", "used": 50, "window_secs": 7 * DAY, "resets_at": now + DAY}
        self.fakes["codex"].answer("usage", json.dumps({"meters": [week]}))
        akconfig.write(self.home, {"astra": "codex"},
                       providers={"openai": {"mode": "subscription", "accounts": ["default"]}},
                       settings={"money": {"currency": "EUR"}})
        self.home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {
            "openai": {"accounts": {"default": {"fetched_at": now, "meters": [week]}}}}})
        self.home.write(".agentkit/state/logins.json", {"openai": {
            "default": {"email": None, "ends": None, "plan": "promax", "checked_at": now}}})
        then = now - pro_days_ago * DAY
        with closing(sqlite3.connect(self.home.path / ".agentkit/history.db")) as db, db:
            for table, columns in TABLES.items():
                db.execute(f"CREATE TABLE {table} ({columns})")
            for ago, used in ((2 * HOUR, 10), (HOUR, 20)):
                db.execute("INSERT INTO meter_readings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           ("openai", "default", "weekly", used, then + DAY, 7 * DAY,
                            then - ago, "probe", "pro", None))
        self.enter_money("6 Astra")

    def enter_money(self, first_model):
        self.term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait(f"› {first_model}")
        self.term.keys(*["j"] * 30, "k")
        self.term.wait(shows(r"› Money +€ euros"))
        self.term.keys("Enter")

    def test_a_past_plan_shows_under_held_out_of_in_all_and_takes_your_price(self):
        self.open_money(pro_days_ago=14)
        self.term.wait(page(("Currency", "€ euros"),
                            ("VAT", "none"),
                            ("OpenAI · Pro Max", "€429 a month"),
                            ("OpenAI · pro", "no price in euros · no login now · counts none of its meter"),
                            ("In all", "€429 a month")))
        self.term.keys("Down", "Down", "Down", "Enter")
        self.term.wait(shows(r"    a month · empty: the list price", r"  ⏎ save   esc back"))
        self.term.type("180")
        self.term.keys("Enter")
        self.term.wait(shows(r"  OpenAI · Pro Max +€429 a month",
                             r"› OpenAI · pro +€180 a month · your price · no login now · counts none of its meter",
                             r"  In all +€429 a month"))
        self.assertEqual(akconfig.read(self.home).get("money"), {
            "currency": "EUR", "paid": {"EUR": {"openai": {"pro": 180}}}})
        self.term.keys("Up", "Up", "Up", "Space")
        self.term.wait(page(("Currency", "$ US dollars"),
                            ("VAT", "none"),
                            ("OpenAI · Pro Max", "$500 a month"),
                            ("OpenAI · pro", "$200 a month · no login now · counts none of its meter"),
                            ("In all", "$500 a month")))

    def test_a_plan_read_only_before_the_window_has_no_row(self):
        self.open_money(pro_days_ago=35)
        self.term.wait(page(("Currency", "€ euros"),
                            ("VAT", "none"),
                            ("OpenAI · Pro Max", "€429 a month"),
                            ("In all", "€429 a month")))


if __name__ == "__main__":
    unittest.main()
