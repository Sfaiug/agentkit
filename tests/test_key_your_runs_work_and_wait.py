"""Each table of `config · your runs` shows `work` and `wait` per merged task where `time`
stood (building and reviewing in `work`, the task's own checks and waiting in `wait`, in all for
a row with none live, its usage then ending ` in all`, no `time` column on any table), on 104
cells, the narrowest where every table stands in columns, the first line says the team's hours as
`<work> of work and <wait> of wait per merged task`, and the note under the tables says what work
and wait hold in one line.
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
from test_key_your_runs_screen import HEAD, ORCH_KEYS, body_lines, last_line

# Distinct hours for each of ledger.HOURS' four parts so moving or dropping any part changes work
# or wait:
# - bolt (20 tasks, 10 live): 1.0 h build + 0.6 h review = 1.6 h work (3.2 h/live);
#   0.4 h checks + (0.5 + 0.3 + 0.2 + 0.1 = 1.1 h) waiting = 1.5 h wait (3.0 h/live).
# - gale (20 tasks, 20 live): 0.8 h build + 0.3 h review = 1.1 h work (1.1 h/live);
#   0.7 h checks + (1.0 + 1.0 + 0.5 + 0.5 = 3.0 h) waiting = 3.7 h wait (3.7 h/live).
# - echo (20 tasks, 0 live): bolt's hours, 32.0 h work and 30.0 h wait in all.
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
class YourRunsWorkAndWait(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open_your_runs(self, size=(104, 30)):
        term = Terminal(self.home, size=size, env=ENV)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s))
        self.assertTrue(shown[0].startswith(
            HEAD if size[0] >= 100 else "agentkit · your runs · new seats"), shown[0])
        self.assertEqual(last_line(shown), ORCH_KEYS)
        return term, body_lines(shown)

    def test_each_table_and_the_team_line_say_work_and_wait_per_merged_task(self):
        term, body = self.open_your_runs()
        self.assertEqual(
            body[0],
            "Your team now: 10 of 20 tasks merged, 3.2 h of work and 3.0 h of wait per merged task")
        headings = [line for line in body if line.startswith(("ORCHESTRATOR", "BUILDER", "REVIEWER"))]
        self.assertEqual(len(headings), 3, body)
        for heading in headings:
            self.assertNotIn("time", heading.split())
            self.assertEqual(heading.split()[-3:], ["work", "wait", "usage"])
        # Each role's live rows carry work and wait per merged task; echo (0 live) says them in all
        self.assertEqual(
            [line for line in body if line.startswith(("●", "○", "■", "□"))],
            [f"● {NOVA} high     20    50% 30–70           -           -            -  3.2 h  3.0 h      -",
             f"■ Bolt 3 max{' ' * 16}20    50% 30–70                35%      2.1  3.2 h  3.0 h      -",
             f"□ gale high{' ' * 17}20  100% 84–100                75%      1.2  1.1 h  3.7 h      -",
             f"■ Crux 2[ medium{' ' * 12}20    50% 30–70     2.3           -            -   3.2 h   3.0 h"
             "         -",
             f"□ echo medium{' ' * 15}20      0% 0–16     4.0           -            -  32.0 h  30.0 h"
             "  - in all"])
        # The note explains what work and wait hold, in one line, with no `time`
        note = body[len(body) - list(reversed(body)).index(""):]
        self.assertIn("work: building and reviewing, wait: the task's own checks and waiting", note)
        self.assertFalse(any("time" in line.split() for line in note), note)
        # Marking gale beside bolt sums all four parts across both (54 h work, 104 h wait / 30 live)
        term.keys("Down", "Down", "Space")
        marked = body_lines(lines(term.wait(lambda s: "■ gale high" in s and "Marked together:" in s)))
        self.assertEqual(
            marked[0],
            "Marked together: 30 of 40 tasks merged, 1.8 h of work and 3.5 h of wait per merged task")
        self.assertIn(
            f"● {NOVA} high     40    75% 60–86           -           -            -  1.8 h  3.5 h      -",
            marked)
        self.assertIn(
            f"■ Crux 2[ medium{' ' * 12}40    75% 60–86     1.4           -           0%   1.8 h   3.5 h"
            "         -",
            marked)
        # On 80 cells too, work and wait stay together on one line of the note
        term.resize(80, 44)
        narrow = body_lines(lines(term.wait(lambda s: "  tasks 40" in s and "week on its plan" in s)))
        self.assertIn("work: building and reviewing, wait: the task's own checks and waiting", narrow)

    def test_folded_rows_show_work_and_wait_and_in_all_for_zero_live(self):
        _, body = self.open_your_runs(size=(40, 56))
        self.assertFalse(any("time" in line.split() for line in body), body)
        self.assertIn("  work 3.2 h  wait 3.0 h  usage -", body)
        self.assertIn("  work 1.1 h  wait 3.7 h  usage -", body)
        echo_at = body.index("□ echo medium")
        echo_lines = body[echo_at:body.index("", echo_at)]
        self.assertEqual(echo_lines, ["□ echo medium",
                                      "  tasks 20  merged 0% 0–16  issues 4.0",
                                      "  taken back -  broke later -",
                                      "  work 32.0 h  wait 30.0 h", "  usage - in all"])


if __name__ == "__main__":
    unittest.main()
