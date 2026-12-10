"""`Your runs` is the last row of `c`, after `Money`, with no value and no key of its own:
`c`'s key line holds no `r your runs`, typing `r` on `c` leaves `c` on the screen, Enter (or a
click) on `Your runs` opens `config · your runs · new seats` (or `· <seat>`), and over a seat
whose record will not read Enter on `Your runs` opens nothing.
Black-box: `AK_BIN` in a terminal over tests/test_key_models_own_tables.py's history, with a dead
proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akboards import ENV, lines
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import TEAMS, home_of
from test_key_your_runs_screen import HEAD, ORCH_KEYS, last_line

NO_COLOR_ENV = {**ENV, "NO_COLOR": "1"}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsIsARowOfC(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)

    def open_c(self, size=(100, 40), seat=None):
        term = Terminal(self.home, *(("attach", "--overlay") if seat else ()), size=size,
                        env={**NO_COLOR_ENV, **({"AGENTKIT_SESSION": seat} if seat else {})})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        return term, lines(term.wait("Your runs"))

    def test_your_runs_is_last_after_money_r_does_nothing_and_enter_opens_it(self):
        term, shown = self.open_c()
        at = shown.index("  Your runs")
        self.assertTrue(shown[at - 1].startswith("  Money "), shown)
        self.assertEqual(shown[at + 1], "", shown)
        self.assertTrue(shown[at + 2].startswith("  Version "), shown)
        self.assertNotIn("r your runs", last_line(shown))
        # `r` on `c` does nothing: the following `Down` still moves the highlight on `c`
        first = next(line for line in shown if line.startswith("› "))
        term.keys("r", "Down")
        after_r = lines(term.wait(lambda s: any(l.startswith("› ") and l != first for l in lines(s))))
        self.assertTrue(after_r[0].startswith("agentkit · config "), after_r[0])
        self.assertNotIn("r your runs", last_line(after_r))
        # Enter on `Your runs` opens `config · your runs · new seats`; Esc returns to it
        term.keys(*["Down"] * 20)
        on_row = lines(term.wait("› Your runs"))
        self.assertIn("⏎ open", last_line(on_row))
        self.assertNotIn("r your runs", last_line(on_row))
        term.keys("Enter")
        opened = lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s))
        self.assertTrue(opened[0].startswith(HEAD), opened[0])
        self.assertEqual(last_line(opened), ORCH_KEYS)
        term.keys("Escape")
        back = lines(term.wait("› Your runs"))
        self.assertTrue(back[0].startswith("agentkit · config "), back[0])

    def test_on_an_unreadable_seat_record_enter_on_your_runs_opens_nothing(self):
        Seat(self.home, "acme-fix", model="nova")
        term = Terminal(self.home, "attach", "--overlay", size=(100, 40),
                        env={**NO_COLOR_ENV, "AGENTKIT_SESSION": "acme-fix"})
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        self.home.write(".agentkit/state/session-acme-fix.json", "{not json")
        term.keys("c")
        shown = lines(term.wait("Your runs"))
        self.assertIn("acme-fix's roles are not shown", "\n".join(shown))
        self.assertNotIn("r your runs", last_line(shown))
        term.keys(*["Down"] * 20)
        on_row = lines(term.wait("› Your runs"))
        self.assertNotIn("⏎ open", last_line(on_row))
        # Enter on `Your runs` opens nothing: the following `Up` lands on `Money` on `c`
        term.keys("Enter", "Up")
        after = lines(term.wait(lambda s: any(l.startswith("› Money ") for l in lines(s))))
        self.assertTrue(after[0].startswith("agentkit · config "), after[0])
        # A click on `Your runs` moves onto the row and opens nothing either
        row = on_row.index("› Your runs") + 1
        col = on_row[row - 1].index("Your runs") + 1
        term.type(f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m")
        term.wait("› Your runs")
        term.keys("Up")
        clicked = lines(term.wait(lambda s: any(l.startswith("› Money ") for l in lines(s))))
        self.assertTrue(clicked[0].startswith("agentkit · config "), clicked[0])


if __name__ == "__main__":
    unittest.main()
