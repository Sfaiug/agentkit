"""`Your runs` on `c` opens `config · your runs · <seat>` (or `· new seats`): `ak models`'s
lines for that seat's team now, folded to the screen's width, asking
no board, the highlighted first row kept on a page too short for them.
Black-box: `AK_BIN` in a terminal over TEAMS, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import FOLDED, NOTE, NOTE_100, NOVA, OWN, home_of
from test_key_models_own_tables import TEAMS as OWN_TEAMS

KEYS = "  ↑↓ move   ␣ mark   esc back"
ORCH_KEYS = "  ↑↓ move   esc back"    # on the orchestrator drawn in use
HEAD = "agentkit · config · your runs · new seats"
# tests/test_key_models_own_tables.py's history but nova's orchestrating recorded at low and
# gale building 20 tasks, 10 live: each enough for a row here
TEAMS = [OWN_TEAMS[0], ("low", 20, 5, {"orchestrator_effort": "low"}),
         ("gale", 20, 10, OWN_TEAMS[2][3]), OWN_TEAMS[3]]
# `ak models` on 100 cells and on 40 over TEAMS, as the screen draws it
AT_100 = [*OWN[:4],
          f"○ {NOVA} low      20  25% 11–47           -           -            -  6.0 h  5.0 h      -",
          *OWN[4:7],
          f"□ gale high{' ' * 17}20  50% 30–70                35%      2.1  3.0 h  2.5 h      -",
          *OWN[7:-len(NOTE)], *NOTE_100]
AT_40 = [*FOLDED[:10], f"○ {NOVA} low",
         "  tasks 20  merged 25% 11–47", "  plan lines -  answers in -",
         "  missed asks -  work 6.0 h  wait 5.0 h", "  usage -",
         *FOLDED[10:16], "□ gale high", "  tasks 20  merged 50% 30–70",
         "  passed 1st review 35%  reviews 2.1", "  work 3.0 h  wait 2.5 h  usage -", *FOLDED[16:]]
NOVA_40, BOLT_40, GALE_40 = AT_40[5:10], AT_40[17:21], AT_40[21:25]
CRUX_40, ECHO_40 = AT_40[27:31], AT_40[31:36]
FULL_40 = (40, len(AT_40) + 6)


def body_lines(shown):
    """The lines between the rule and the blank line before the key line."""
    end = max((i for i, l in enumerate(shown) if l), default=2)
    return shown[2:end - 1]


last_line = lambda shown: next((l for l in reversed(shown) if l), "")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsScreen(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open_c(self, size=(100, 30), seat=None):
        term = Terminal(self.home, *(("attach", "--overlay") if seat else ()), size=size,
                        env={**ENV, **({"AGENTKIT_SESSION": seat} if seat else {})})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        return term, lines(term.wait("Your runs"))

    def test_your_runs_shows_the_team_line_and_the_three_tables_headings(self):
        term, _ = self.open_c()
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s))
        self.assertTrue(shown[0].startswith(HEAD), shown[0])
        self.assertEqual((body_lines(shown), last_line(shown)), (AT_100, ORCH_KEYS))
        state = self.home.path / ".agentkit/state"
        self.assertEqual([n for n in ("boards.json", "matrix.json") if (state / n).exists()], [])
        # from its top, and on a page of one line the first orchestrator's, the highlighted row
        for rows, want, at in ((12, lambda s: "Your team now:" in s and "esc back" in s and "REVIEWER" not in s, 0),
                               (5, lambda s: s.startswith(HEAD) and "esc back" in s and "Your team now:" not in s, 3)):
            term.resize(100, rows)
            part = lines(term.wait(want))
            self.assertTrue(part[0].startswith(HEAD), part[0])
            self.assertEqual((body_lines(part), last_line(part)), (AT_100[at:at + len(body_lines(part))], ORCH_KEYS))
        # Over a seat, a click on `Your runs` opens that seat's page and folds at 40 cells
        Seat(self.home, "acme-fix", model="nova",
             record={"orchestrator": "nova", "workers": ["bolt"], "reviewers": ["crux"]})
        seat_term, c_shown = self.open_c(size=FULL_40, seat="acme-fix")
        row, col = next((i + 1, l.index("Your runs") + 1) for i, l in enumerate(c_shown) if "Your runs" in l)
        seat_term.type(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m")
        folded = lines(seat_term.wait(lambda s: "esc back" in s and "week on its plan" in s))
        self.assertTrue(folded[0].startswith("agentkit · your runs · acme-fix"), folded[0])
        self.assertEqual(body_lines(folded), AT_40)


if __name__ == "__main__":
    unittest.main()
