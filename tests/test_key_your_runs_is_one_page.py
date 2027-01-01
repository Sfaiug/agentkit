"""`config · your runs` is one page: Enter typed on a row, and a click on a row anywhere -- its
mark, its name, past its last number, another row's while the keys hold the highlight -- turn the
page's own mark of that row there, its title and key line as they were, so no row opens a page of
its own, ↓ moves on from the row the highlight is on, and the same press again leaves the page as
it opened, config.toml as it was.  A click answered after the page turned is on what it draws
then, and the pointer onto `esc back` lights that alone.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_screen.py's
history, with a dead proxy, clicks typed as tests/test_key_one_highlight.py types them and the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_one_highlight import click, point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, AT_40, HEAD, KEYS, ORCH_KEYS, TEAMS, body_lines, last_line
from test_key_your_runs_screen import CRUX_40, ECHO_40, FULL_40, HEAD_40, KEYS_40, NOVA_40


def titled(shown, title=HEAD):
    """Whether `shown`'s header names `title` and nothing more, before its clock."""
    return re.fullmatch(rf"{re.escape(title)} +\d\d:\d\d", shown[0]) is not None


def settled(term, rows, *keys, body=AT_100, title=HEAD, tail=KEYS):
    """`keys` pressed, `term`'s lines plain once titled `title` alone over `body` and `tail`, the
    highlight resting on `rows`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True))) or (
        titled(reads[-1][0], title), reads[-1][1], body_lines(reads[-1][0]),
        last_line(reads[-1][0])) == (True, rows, body, tail))
    return reads[-1][0]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsIsOnePage(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"

    def open(self, size=(100, 30)):
        """`Your runs` on `c`, drawn in every colour on `size` cells."""
        term = Terminal(self.home, size=size, env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        return term

    def test_enter_and_a_click_anywhere_on_a_row_turn_its_mark_on_the_page(self):
        written = self.config.read_bytes()
        term = self.open()
        shown = settled(term, AT_100[3:4], tail=ORCH_KEYS)
        bolt, gale, crux = (shown.index(AT_100[at]) + 1 for at in (7, 8, 11))
        # Enter on the orchestrator in use turns nothing, ↓ moving on from its row
        settled(term, AT_100[4:5], "Enter", "Down")
        for row, at, col in ((bolt, 7, 4), (crux, 11, 1), (gale, 8, 100)):
            turned = ("□" if AT_100[at][0] == "■" else "■") + AT_100[at][1:]
            for press in (lambda: term.type(click(col, row)), lambda: term.keys("Enter")):
                press()
                term.wait(lambda _: (lambda shown, lit: titled(shown) and lit == [turned]
                                     and last_line(shown) == KEYS)(*read(term.screen(colours=True))))
                press()
                settled(term, AT_100[at:at + 1])
        settled(term, AT_100[11:12], "Down")
        self.assertEqual(self.config.read_bytes(), written)

    def test_a_click_answered_after_the_page_turns_is_on_what_it_draws_then(self):
        term, title = self.open((40, FULL_40[1] - 14)), HEAD_40
        settled(term, NOVA_40, body=AT_40[:17], title=title, tail=ORCH_KEYS)
        shown = settled(term, CRUX_40, *["Down"] * 4, body=AT_40[9:27], title=title, tail=KEYS_40)
        # the pointer turns no page, here to nova at low, its first line over the page
        term.type(point(1, shown.index(AT_40[9]) + 1))
        settled(term, AT_40[9:11], body=AT_40[9:27], title=title, tail=KEYS_40)
        keys = ["Down"] * 4 + ["Up"] * 4
        shown = settled(term, AT_40[8:11], *keys, body=AT_40[8:26], title=title, tail=KEYS_40)
        term.type(point(1, shown.index(CRUX_40[0]) + 1))        # and here its last under it
        settled(term, CRUX_40[:-1], body=AT_40[8:26], title=title, tail=KEYS_40)
        # ↓ brings the rest of crux, then moves; where Bolt was is the blank line over REVIEWER
        term.type("jj" + click(1, shown.index(AT_40[16]) + 1))
        settled(term, ECHO_40, body=AT_40[13:], title=title, tail=KEYS_40)

    def test_enter_and_a_click_off_a_rows_mark_then_the_pointer_on_esc_back_light_it_alone(self):
        term = self.open()
        shown = settled(term, AT_100[3:4], tail=ORCH_KEYS)
        row = shown.index(AT_100[3]) + 1
        term.keys("Enter")
        # the pointer then onto `esc back`: its item lit, no row
        term.type(click(4, row) + point(ORCH_KEYS.index("esc back") + 1, shown.index(ORCH_KEYS) + 1))
        reads = []
        term.wait(lambda _: reads.append(read(term.screen(colours=True)))
                  or reads[-1][1] == [ORCH_KEYS] and titled(reads[-1][0]))
        self.assertEqual(body_lines(reads[-1][0]), body_lines(shown))


if __name__ == "__main__":
    unittest.main()
