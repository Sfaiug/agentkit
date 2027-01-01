"""Each table of `config · your runs` shows `time` per merged task, a builder's its building and
a reviewer's its reviewing, in all for a row with none live, its price then ending ` in all`, a
task's own checks and waits in none; the first line says the hours of the three together.
Black-box: `AK_BIN` in a terminal over a history whose tasks have known hours of each of the four
parts, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, home_of
from test_key_your_runs_screen import (HEAD, HEAD_40, KEYS, ORCH_KEYS, body_lines, last_line,
                                       your_runs_drawn)

# Distinct hours for each of ledger.HOURS' four parts so a part in the wrong role, or a check or
# wait in any, changes a time:
# - bolt (20 tasks, 10 live): 1.0 h build (2.0 h/live), 0.6 h review (1.2 h/live);
# - gale (20 tasks, 20 live): 0.8 h build, 0.3 h review;
# - echo (20 tasks, 0 live): bolt's hours, 20.0 h build and 12.0 h review in all.
BOLT_HOURS = {"executor_seconds": 3600, "reviewer_seconds": 2160, "done_when_seconds": 1440,
              "slot_wait_seconds": 1800, "suite_wait_seconds": 1080,
              "merge_wait_seconds": 720, "lander_wait_seconds": 360}
GALE_HOURS = {"executor": "gale", "executor_effort": "high",
              "executor_seconds": 2880, "reviewer_seconds": 1080, "done_when_seconds": 2520,
              "slot_wait_seconds": 3600, "suite_wait_seconds": 3600,
              "merge_wait_seconds": 1800, "lander_wait_seconds": 1800}
TEAMS = [("bolt", 20, 10, BOLT_HOURS),
         ("gale", 20, 20, GALE_HOURS),
         ("echo", 20, 0, {"reviewer": "echo", **BOLT_HOURS})]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsTime(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open_your_runs(self, size=(104, 30)):
        term = Terminal(self.home, size=size, env=ENV)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        shown = lines(term.wait(your_runs_drawn))
        self.assertTrue(shown[0].startswith(HEAD_40 if size[0] == 40 else HEAD), shown[0])
        self.assertEqual(last_line(shown), ORCH_KEYS)
        return term, body_lines(shown)

    def test_each_table_and_the_team_line_say_the_time_per_merged_task(self):
        term, body = self.open_your_runs()
        self.assertEqual(
            body[0],
            "  Your team   20 tasks    50% merged    3.2 h of work a merged task")
        headings = [line for line in body if line.startswith(("ORCHESTRATOR", "BUILDER", "REVIEWER"))]
        self.assertEqual(len(headings), 3, body)
        for heading in headings:
            self.assertEqual(heading.split()[-2:], ["time", "$"])
        # Each role's live rows carry its time per merged task; echo (0 live) says it in all
        self.assertEqual(
            [line for line in body if line.startswith(("●", "○", "■", "□"))],
            [f"● {NOVA} high     20     50%  ━━━━━─────            –     –  –",
             f"■ Bolt 3 max{' ' * 16}20     50%  ━━━━━─────                35%      2.1  2.0 h  –",
             f"□ gale high{' ' * 17}20    100%  ━━━━━━━━━━                75%      1.2  0.8 h  –",
             f"■ Crux 2[ medium{' ' * 12}20     50%  ━━━━━─────     2.3             –            –"
             "   1.2 h"
             "         –",
             f"□ echo medium{' ' * 15}20      0%  ──────────     4.0             –            –"
             "  12.0 h"
             "  – in all"])
        # Marking gale beside bolt sums both's (36 h of building, 18 h of reviewing / 30 live)
        term.keys("Down", "Down", "Space")
        marked = body_lines(lines(term.wait(
            lambda s: "■ gale high" in s and "Marked together" in s and your_runs_drawn(s, KEYS))))
        self.assertEqual(
            marked[0],
            "  Marked together   40 tasks    75% merged    1.8 h of work a merged task")
        self.assertIn(
            f"● {NOVA} high     40     75%  ━━━━━━━╸──            –     –  –",
            marked)
        self.assertIn(
            f"■ Crux 2[ medium{' ' * 12}40     75%  ━━━━━━━╸──     1.4             –           0%"
            "   0.6 h         –",
            marked)

    def test_folded_rows_show_the_time_and_in_all_for_zero_live(self):
        _, body = self.open_your_runs(size=(40, 56))
        self.assertIn("  time 2.0 h  –", body)
        self.assertIn("  time 0.8 h  –", body)
        self.assertEqual(body[-4:], ["□ echo medium",
                                     "  tasks 20  merged 0%  issues 4.0",
                                     "  false alarms –  broke later –",
                                     "  time 12.0 h  – in all"])


if __name__ == "__main__":
    unittest.main()
