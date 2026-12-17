"""On `ak models` a row of 20 tasks or more with no merge says its work, wait and usage in all,
its last cell ending ` in all`, and the team line says them likewise in its own words, so what
tasks that never merged took is on a screen, split across the three roles (the owner, 24 Nov
2026: "with thrown away rounds as well, all spend we do shall flow in the calcualtion and
correctly split across the three roles").

Black-box: the program `AK_BIN` names over tests/test_key_models_own_tables.py's `used_home`, its
team now's 20 tasks none merged, each 1.5 h of work and 1.25 h of wait, its plans priced in
dollars; judged by the output and the exit code.  Fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akscreen import ENV
from test_key_models_own_tables import MODELS, NOVA, WIDE, used_home

# orchestrating 7 points of a $200 plan, building 12 of another, reviewing 4 of a $500 plan,
# each week 12/52 of a month, over all 20 tasks
TEAM = ["Your team now: 0 of 20 tasks merged, 30.0 h of work and 25.0 h of wait in all, "
        "$13.39 in all",
        "  orchestrating  ━━━━━━╸────  $3.23 · 7.0% in all",
        "  building       ━━━━━━━━━━━  $5.54 · 12.0% in all",
        "  reviewing      ━━━━━━━━━──  $4.62 · 4.0% in all"]
ROWS = [f"● {NOVA} high 20 0% 0–16 - - - 30.0 h 25.0 h $3.23 · 7.0% in all",
        "■ Bolt 3 max 20 0% 0–16 0% 3.0 30.0 h 25.0 h $5.54 · 12.0% in all",
        "■ Crux 2[ medium 20 0% 0–16 4.0 - - 30.0 h 25.0 h $4.62 · 4.0% in all"]


class YourRunsRowNoneMergedSaysItsTotal(unittest.TestCase):
    def test_the_team_line_and_each_row_say_what_unmerged_tasks_took_in_all(self):
        with used_home("reviewer", merged=0) as home:
            akconfig.write(home, MODELS, orchestrator="nova", workers=["bolt"],
                           reviewers=["crux"], settings={"money": {"currency": "USD"}},
                           providers={"anthropic": {"mode": "subscription",
                                                    "accounts": ["default"]},
                                      "openai": {"mode": "subscription",
                                                 "accounts": ["default", "second"]}})
            done = home.ak("models", env={**ENV, "COLUMNS": str(WIDE)})
        self.assertEqual(done.code, 0, done.err)
        shown = done.out.splitlines()
        self.assertEqual(shown[:shown.index("")], TEAM)
        self.assertEqual([" ".join(line.split()) for line in shown
                          if line.startswith(("●", "■"))], ROWS)


if __name__ == "__main__":
    unittest.main()
