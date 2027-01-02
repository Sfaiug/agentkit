"""`config · your runs` turns its page with the keys.  On 100 by 9 cells (three body
lines, the first row opening under its heading, the team line above the pane) ↓ brings each row with
its heading, the last with what stands under it, its partners, and ↑ on the first row and ↓ on the
last change nothing, as on a pane that holds the whole page, the row staying lit, as the row a key
after them moves to or marks says.  On a pane short of three lines ↓ to the last row takes the team
line off it and ↑ to the first brings it back; the pointer onto the first row lights it on a page
that stands still, and onto no row leaves it lit, the next key moving on from there.  The only row
there is turns to either end.
Black-box: `AK_BIN` in a terminal in every colour over one row a table, with a dead proxy, the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import MODELS, home_of
from test_key_one_highlight import point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, HEAD, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line

WHOLE = """\
  Your team   24 tasks    75% merged    2.0 h of work a merged task

  orchestrates                tasks  merged           missed asks            time                $
  ● Acme Nova 7 Plus high        24  ━━━━━━━╸──  75%            –               –                –

  builds                      tasks  merged               reviews            time                $
  ■ Bolt 3           max         24  ━━━━━━━╸──  75%          1.7           1.3 h                –

  reviews                     tasks  merged           broke later            time                $
  ■ Crux 2[          medium      24  ━━━━━━━╸──  75%            –           0.7 h                –
""".splitlines()


def settled(term, rows, body, tail, *keys, head=""):
    """`keys` pressed, `term`'s lines plain once the highlight rests on `rows` over `body` with
    key line `tail` and header starting with `head`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True)))
              or (reads[-1][1], body_lines(reads[-1][0]), last_line(reads[-1][0]))
              == (rows, body, tail) and reads[-1][0][0].startswith(head))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsTurnsItsPage(unittest.TestCase):
    def open(self, size, teams=TEAMS[:1], *metered):
        """`Your runs` on `c` over `teams`, drawn in every colour on `size`, the
        usage of `metered` read."""
        self.home = home_of(teams)
        self.addCleanup(self.home.close)
        if metered:
            self.home.metered(*metered)
        self.term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Your runs")

    def over(self, press, line=3):
        """`press` with the pointer on a tab, they on `line`."""
        self.term.type(point(5, line))
        self.term.wait("⏎ open")
        self.term.type(press)

    def test_on_100_by_9_each_row_stands_under_its_heading(self):
        self.open((100, 9))
        settled(self.term, WHOLE[3:4], WHOLE[2:4], ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE[5:7], KEYS, "Up", "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE[9:10], KEYS, "Down", head=HEAD)    # over its partners
        settled(self.term, WHOLE[3:4], WHOLE[2:4], ORCH_KEYS, "Down", "Up", "Up", head=HEAD)

    def test_the_only_row_turns_to_the_lines_over_it_and_to_those_under_it(self):
        with patch.dict(MODELS, bolt={**MODELS["bolt"], "exec_effort": ""},
                        crux={**MODELS["crux"], "review_effort": ""}):
            self.open((100, 12), (), "anthropic", "openai")
        sole = """\
  Your team   no tasks yet

  orchestrates   tasks  merged                    missed asks                     time           $
    under 20 tasks  Acme Nova 7 Plus high

  builds         tasks  merged              passed 1st review      reviews        time           $

  reviews        tasks  merged           issues  false alarms  broke later        time           $
""".splitlines()
        for body, *keys in ((sole[:6],), (sole[2:], "Down", "Space", "Enter"), (sole[:6], "Up")):
            settled(self.term, sole[3:4], body, ORCH_KEYS, *keys, head=HEAD)
        # more models folded into that row, on a pane with meters and tabs over the page and too few lines
        config = self.home.path / ".agentkit/config.toml"
        config.write_text(config.read_text() + "\n[defaults.role_choices.orchestrator]\n" + "".join(
            f'{name} = ["high", "medium"]\n' for name in ("nova", "bolt", "crux", "echo", "gale")))
        self.term.resize(32, 22)
        self.term.wait(lambda screen: "ChatGPT" in screen and "↓ more" in screen)
        top = body_lines(read(self.term.screen(colours=True))[0])
        self.assertIn("Your team", top[0])
        for press, turned in (("\x1b[B", False), ("\x1b[<65;5;6M", True)):     # ↓, then the wheel
            if turned:
                self.term.keys("Down")
                self.term.wait("↑ more")
            self.over(press, 6)
            self.term.wait(lambda screen: "⏎ open" not in screen)
            self.term.wait("↑ more" if turned else "Your team")
            self.assertEqual(body_lines(read(self.term.screen(colours=True))[0]) == top, not turned)

    def test_on_a_pane_holding_the_page_up_on_the_first_and_down_on_the_last_change_nothing(self):
        # the frame after ↑ or ↓ there is the one before it: the key after it says where it
        # left the highlight, ↓ ↓ on bolt where ↑ led to the tab, Space unmarking crux where ↓
        # did not
        self.open((100, 30))
        settled(self.term, WHOLE[3:4], WHOLE, ORCH_KEYS, head=HEAD)
        settled(self.term, WHOLE[6:7], WHOLE, KEYS, "Up", "Down", "Down", head=HEAD)
        settled(self.term, WHOLE[9:10], WHOLE, KEYS, "Down", head=HEAD)
        crux = "  □" + WHOLE[9][3:]
        unmarked = [WHOLE[0].replace("Your team", "Marked together"), *WHOLE[1:9], crux]
        settled(self.term, [crux], unmarked, KEYS, "Down", "Space", head=HEAD)
        settled(self.term, WHOLE[6:7], unmarked, KEYS, "Up", head=HEAD)

    def test_the_pointer_turns_no_page_and_a_key_to_the_first_row_brings_the_team_line(self):
        self.open((100, 24), TEAMS)     # six lines under the tables are the lit row's partners'
        settled(self.term, AT_100[3:4], AT_100[:10], ORCH_KEYS, head=HEAD)
        # another orchestrator marked, so the first row is one the pointer lights
        page = [*AT_100[:3], "  ○" + AT_100[3][3:], "  ●" + AT_100[4][3:], *AT_100[5:]]
        settled(self.term, page[4:5], page[:10], ORCH_KEYS, "Down", "Space", head=HEAD)
        shown = settled(self.term, page[12:], page[3:], KEYS, *["Down"] * 4, head=HEAD)
        self.term.type(point(5, shown.index(page[3]) + 1))
        settled(self.term, page[3:4], page[3:], KEYS, head=HEAD)
        self.term.type(point(5, shown.index("", 3) + 1))
        settled(self.term, page[4:5], page[3:], ORCH_KEYS, "Down", head=HEAD)
        settled(self.term, page[3:4], page[:10], KEYS, "Up", head=HEAD)
        settled(self.term, page[12:], page[3:], KEYS, *["Down"] * 5, head=HEAD)
        for press, row, body in (("\x1b[<65;5;3M", page[12:], page[3:]),     # the wheel: on from there
                                 ("\x1b[B", page[3:4], page[:10])):     # ↓: the first row, the page at its top
            self.over(press)
            settled(self.term, row, body, KEYS, head=HEAD)
        # and where the pointer lit that row on its way up over a page turned down
        shown = settled(self.term, page[12:], page[3:], KEYS, *["Down"] * 5, head=HEAD)
        self.term.type(point(5, shown.index(page[3]) + 1))
        settled(self.term, page[3:4], page[3:], KEYS, head=HEAD)
        self.over("\x1b[B")
        settled(self.term, page[3:4], page[:10], KEYS, head=HEAD)


if __name__ == "__main__":
    unittest.main()
