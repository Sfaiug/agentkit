"""On `config · your runs · new seats` Space acts only where the drawn page holds the highlighted
row's first line, the one with its mark and name: on 40 by 6 cells, where the page holds no table
line, and on 40 by 8, where a folded row's last line alone shows, Space on a marked reviewer's row
changes neither the page nor config.toml's bytes; back on 100 by 30 the same Space takes the
page's mark off it.  Black-box: `AK_BIN` in a terminal in every colour over
tests/test_key_models_own_tables.py's history, with a dead proxy, the highlight read as
tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import FOLDED, NOVA, TEAMS, home_of
from test_key_your_runs_highlight import COLOURED, read, rested
from test_key_your_runs_screen import AT_100, KEYS, KEYS_40, body_lines, last_line
from test_key_your_runs_space_marks import MARKED_NOTE_100


def settled(term, rows, body, *keys, tail=KEYS):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` and the
    key line is drawn (distinguishing a redrawn short pane from a cropped tall one)."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsHiddenRow(unittest.TestCase):
    def setUp(self):
        """`Your runs` on `c` over TEAMS, on 100 by 30 cells, the highlight on its first row."""
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("agentkit · config")
        self.term.keys(*["Down"] * 20, "Enter")
        self.assertEqual(last_line(rested(self.term, AT_100[3:4], AT_100)), KEYS)

    def space_ignored(self, shown, body):
        """Space on `shown`, then the pointer onto `esc back` so Space has been read without
        clearing any note it might have printed: neither the page nor config.toml's bytes change."""
        written, tail = self.config.read_bytes(), KEYS_40[-1]
        self.term.keys("Space")
        self.term.type(f"\x1b[<35;{tail.index('esc back') + 1};{shown.index(tail) + 1}M")
        settled(self.term, [tail], body, tail=tail)
        self.assertEqual(self.config.read_bytes(), written)

    def test_on_40_by_6_space_does_nothing_and_back_on_100_by_30_it_unmarks(self):
        rested(self.term, AT_100[11:12], AT_100, *["Down"] * 4)
        self.term.resize(40, 6)
        self.space_ignored(settled(self.term, [], [], tail=KEYS_40[-1]), [])
        self.term.resize(100, 30)
        settled(self.term, AT_100[11:12], AT_100)
        crux = "□" + AT_100[11][1:]
        rested(self.term, [crux], [
            "Marked together: 23 of 74 tasks went live, 8.8 h per task live, 3.2 h of it waiting",
            *AT_100[1:3],
            f"● {NOVA} high     54        33%           -           -         -   8.2 h      -",
            *AT_100[4:7],
            f"■ Bolt 3 max{' ' * 16}74        31%                22%      2.5  8.8 h      -",
            *AT_100[8:11], crux, AT_100[12], "", *MARKED_NOTE_100], "Space")

    def test_on_40_by_8_showing_only_a_rows_last_line_space_does_nothing(self):
        rested(self.term, AT_100[12:13], AT_100, *["Down"] * 5)
        self.term.resize(40, 8)
        settled(self.term, FOLDED[27:28], FOLDED[27:28], tail=KEYS_40[-1])
        shown = settled(self.term, FOLDED[24:25], FOLDED[24:25], "Up", tail=KEYS_40[-1])
        self.space_ignored(shown, FOLDED[24:25])


if __name__ == "__main__":
    unittest.main()
