"""On `config · your runs` the key line names `␣ mark` exactly while Space would mark the keys'
row: never once ↓ on the last row turns the page on to the note, nor while the row's mark is
off the page (at 40 by 6 on every row the keys reach, at 40 by 7 on a folded row's last line),
and Space there changes nothing; ↑ back onto the row, or sizing back so its mark is drawn,
brings `␣ mark` back, and Space, a click on `␣ mark` and a click on the row's mark then mark as
today.  A `␣ mark` left unnamed takes no body line from the orchestrator in use on 24 by 7, and
the pointer putting the highlight out leaves the key line as the keys' row has it: a click on
`␣ mark` under the pointer brings the highlight back, one on `esc back` goes back to `config`.
config.toml is never written.

Black-box: `AK_BIN` in a terminal in every colour over `tests/test_key_your_runs_screen.py`'s
history, with a dead proxy, pointer moves and clicks typed as `tests/test_key_one_highlight.py`
types them.  Fails on main and against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, home_of
from test_key_one_highlight import click, point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import CRUX_40, ECHO_40
from test_key_your_runs_space_marks import MARKED_NOTE_100


def settled(term, rows, body, tail, *keys):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` with
    key line `tail`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsNamesSpaceOnlyWhereItMarks(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"
        self.written = self.config.read_bytes()

    def tearDown(self):
        self.assertEqual(self.config.read_bytes(), self.written)

    def open_your_runs(self, size):
        """`Your runs` on `c`, drawn in every colour on `size` cells."""
        term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane,
                        "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        return term

    def point_esc(self, term, shown, body, tail=ORCH_KEYS):
        """Move the pointer onto `esc back` on `shown` and wait for it to light."""
        term.type(point(tail.index("esc back") + 1, shown.index(tail) + 1))
        return settled(term, [tail], body, tail)

    def test_turned_past_the_last_row_drops_space_until_up_returns_to_it(self):
        # 100 by 14 holds 8 body lines: the last row (echo, line 12) opens with lines 12..19 and
        # ↓ turns on to lines 13..20 (the note's last line), hiding echo with the highlight out.
        term = self.open_your_runs((100, 14))
        settled(term, AT_100[3:4], AT_100[:8], ORCH_KEYS)
        settled(term, AT_100[12:13], AT_100[12:20], KEYS, *["Down"] * 5)
        turned = settled(term, [], AT_100[13:], ORCH_KEYS, "Down")
        self.assertNotIn("␣", last_line(turned))
        # No row is in the body, so pointing at `esc back` lights it without setting `away`; Space
        # then reaches _your_runs directly, puts that light out and leaves marks and note as they are.
        self.point_esc(term, turned, AT_100[13:])
        settled(term, [], AT_100[13:], ORCH_KEYS, "Space")
        # ↑ back onto echo restores `␣ mark`; Space then marks it, and clicking its mark unmarks it.
        back = settled(term, AT_100[12:13], AT_100[12:20], KEYS, "Up")
        echo_marked = "■" + AT_100[12][1:]
        marked_body = [echo_marked, "", *MARKED_NOTE_100[:6]]
        marked = settled(term, [echo_marked], marked_body, KEYS, "Space")
        term.type(click(1, marked.index(echo_marked) + 1))
        settled(term, AT_100[12:13], AT_100[12:20], KEYS)
        # Clicking `␣ mark` on the key line also marks while it is offered, and clicking the mark
        # restores it again.
        keys_row = back.index(KEYS) + 1
        term.type(click(KEYS.index("␣") + 1, keys_row))
        marked = settled(term, [echo_marked], marked_body, KEYS)
        term.type(click(1, marked.index(echo_marked) + 1))
        settled(term, AT_100[12:13], AT_100[12:20], KEYS)
        # Hovering the key line keeps its targets in place: clicking `␣ mark` stays on Your runs
        # (restoring the highlight) and clicking `esc back` returns to config, its `Your runs`
        # row under a title that is not Your runs'.
        mark_col = KEYS.index("␣") + 2
        term.type(point(mark_col, keys_row))
        settled(term, [KEYS], AT_100[12:20], KEYS)
        term.type(click(mark_col, keys_row))
        settled(term, AT_100[12:13], AT_100[12:20], KEYS)
        esc_col = KEYS.index("esc back") + 2
        term.type(point(esc_col, keys_row))
        settled(term, [KEYS], AT_100[12:20], KEYS)
        term.type(click(esc_col, keys_row))
        term.wait(lambda shown: "Your runs" in shown and "your runs" not in lines(shown)[0])

    def test_too_small_for_the_mark_drops_space_on_every_row(self):
        term = self.open_your_runs((100, 30))
        settled(term, AT_100[3:4], AT_100, ORCH_KEYS)
        # 24 by 7 wraps the full key line to 2 rows, but the in-use orchestrator's 1-line key line
        # keeps its one body row visible.
        term.resize(24, 7)
        orch = f"● {NOVA} high"
        settled(term, [orch], [orch], ORCH_KEYS)
        # 40 by 6 leaves no body line: step through all 6 rows (Nova high through echo), checking
        # each names no `␣` and ignores Space.
        term.resize(40, 6)
        small = settled(term, [], [], ORCH_KEYS)
        for step in range(6):
            if step:
                small = settled(term, [], [], ORCH_KEYS, "Down")
            self.assertNotIn("␣", last_line(small))
            self.point_esc(term, small, [])
            small = settled(term, [], [], ORCH_KEYS, "Space")
        # Resizing back proves the keys reached the 6th row (echo) and no Space flipped any mark.
        term.resize(100, 30)
        settled(term, AT_100[12:13], AT_100, KEYS)
        # 40 by 7 holds 1 body line: on echo and Crux, whose last folded line alone shows, the mark
        # is off the page so the key line names no `␣` and Space changes nothing.
        term.resize(40, 7)
        echo_last = settled(term, ECHO_40[-1:], ECHO_40[-1:], ORCH_KEYS)
        self.assertNotIn("␣", last_line(echo_last))
        term.keys("Space")
        self.point_esc(term, echo_last, ECHO_40[-1:])
        # Up moves to Crux (last folded line alone shown).
        crux_last = settled(term, CRUX_40[-1:], CRUX_40[-1:], ORCH_KEYS, "Up")
        self.assertNotIn("␣", last_line(crux_last))
        term.keys("Space")
        self.point_esc(term, crux_last, CRUX_40[-1:])
        # Resizing back brings Crux's mark and `␣ mark` back; Space wakes Crux, then unmarks it.
        term.resize(100, 30)
        crux_back = settled(term, AT_100[11:12], AT_100, KEYS, "Space")
        self.assertIn("␣ mark", last_line(crux_back))
        crux_open = "□" + AT_100[11][1:]
        term.keys("Space")
        term.wait(lambda _: read(term.screen(colours=True))[1] == [crux_open])


if __name__ == "__main__":
    unittest.main(verbosity=2)
