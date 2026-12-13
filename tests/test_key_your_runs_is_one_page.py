"""`config · your runs` is one page: Enter typed on a row, and a click on a row anywhere but its
mark -- another row's name while the keys hold the highlight, the highlighted row's name or past
its last number, or a mark the page turned away before the click was answered -- leave the page
as it was, its title, highlight and key line (`↑↓ move   ␣ mark   esc back`) included, so ↓ moves
on from the row the highlight was on, the pointer onto a row's name puts the highlight out as
blank space, onto its mark lights it and onto `esc back` lights that alone; a click on a mark
flips the page's own mark, config.toml as it was.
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
from test_key_your_runs_screen import BOLT_40, ECHO_40, FULL_40, NOVA_40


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
        term.wait("esc leave")
        term.keys("c")
        term.wait("agentkit · config")
        term.keys(*["Down"] * 20, "Enter")
        return term

    def test_enter_and_a_click_off_a_rows_mark_change_nothing(self):
        written = self.config.read_bytes()
        term = self.open()
        shown = settled(term, AT_100[3:4], tail=ORCH_KEYS)
        bolt, gale, crux = (shown.index(AT_100[at]) + 1 for at in (7, 8, 11))
        settled(term, AT_100[4:5], "Enter", "Down")
        # on Bolt's name, the keys' highlight on the orchestrator above it: ↓ still moves from there
        term.type(click(4, bolt))
        settled(term, AT_100[7:8], "Down")
        term.type(click(4, bolt) + click(100, bolt))
        settled(term, AT_100[8:9], "Enter", "Down")
        settled(term, AT_100[7:8], "Up")
        # on gale's name, Bolt lit: the pointer onto gale's name is blank space (nothing lit),
        # and onto gale's mark lights gale
        term.type(click(4, gale) + point(5, gale))
        settled(term, [])
        term.type(point(1, gale))
        settled(term, AT_100[8:9])
        term.type(click(1, crux))
        term.wait(lambda _: read(term.screen(colours=True))[1] == ["□" + AT_100[11][1:]])
        term.type(click(1, crux))
        settled(term, AT_100[11:12])
        self.assertEqual(self.config.read_bytes(), written)

    def test_a_click_answered_after_the_page_turns_is_on_what_it_draws_then(self):
        # Leave 16 folded lines off screen, Bolt lit and echo, the last row, near the foot;
        # the pointer onto echo's mark turns the page on to the note's last line, so a click read
        # with it at Bolt's mark is answered on echo's last line, blank space outside its mark
        term, title = self.open((40, FULL_40[1] - 16)), "agentkit · your runs · new seats"
        settled(term, NOVA_40, body=AT_40[:-16], title=title, tail=ORCH_KEYS)
        shown = settled(term, BOLT_40, "Down", "Down", body=AT_40[:-16], title=title)
        bolt, echo = (shown.index(row[0]) + 1 for row in (BOLT_40, ECHO_40))
        term.type(point(1, echo) + click(1, bolt))
        settled(term, [], body=AT_40[16:], title=title)
        settled(term, ECHO_40, "Space", body=AT_40[16:], title=title)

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
