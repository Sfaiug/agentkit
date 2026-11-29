"""Before any run `config · your runs` draws each marked model's row with no task, and turns as
it does over a history: on a pane that holds the page nothing moves it past the last row; on
one too short for the last row with the whole note, ↓ on that row turns on to the note's last
line, the highlight out, and ↑ back to the row.  Black-box: `AK_BIN` in a terminal in every
colour over a home with no run, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOTE, NOTE_100, home_of
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import body_lines

LAST = "■ Crux 2[ medium             0"       # the reviewer's row, the page's last


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsTurnsItsPage(unittest.TestCase):
    def test_before_any_run_down_past_the_last_row_turns_on_to_the_note_s_last_line(self):
        home = home_of([])
        self.addCleanup(home.close)
        term = Terminal(home, size=(100, 30), env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("r your runs")
        term.keys("r")
        term.wait(lambda _: body_lines(read(term.screen(colours=True))[0])[-1:] == NOTE_100[-1:])
        whole = body_lines(read(term.screen(colours=True))[0])
        self.assertEqual(whole[0], "Your team now has no task yet")
        at = whole.index(LAST)
        rested(term, [LAST], whole, "Down", "Down")
        # the pane holds the page: ↓ on the last row moves nothing.  Its frame is the one before
        # it, so the pane is made wider, where it holds the page too and the note alone folds
        # otherwise: drawn again for no key, the page shows what ↓ left
        term.keys("Down")
        term.resize(120, 30)
        rested(term, [LAST], [*whole[:-len(NOTE_100)], *NOTE])
        # three lines under the rule: the row and the note's first line, then the note's end
        term.resize(100, 9)
        rested(term, [LAST], whole[at:at + 3])
        rested(term, [], whole[-3:], "Down")
        rested(term, [LAST], whole[at:at + 3], "Up")


if __name__ == "__main__":
    unittest.main()
