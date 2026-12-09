"""`config · your runs` is one page: Enter typed on a row, and a click on a row anywhere but its
mark -- another row's name while the keys hold the highlight, the highlighted row's name or past
its last number, or a mark the page turned away before the click was answered -- leave the page
as it was, its title, highlight, the model list's note and key line
(`↑↓ move   ␣ mark   p models   esc back`) included, so ↓ moves on from the row the highlight
was on and the pointer onto a row clicked lights it; a click on a mark flips the page's own mark,
config.toml as it was, and `p` still opens the model list, Esc coming back to the page.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_models_own_tables.py's
history, with a dead proxy, clicks typed as tests/test_key_one_highlight.py types them and the
highlight read as tests/test_key_your_runs_highlight.py reads it; fails against /bin/false."""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akboards import boards, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import FOLDED, MODELS, TEAMS, home_of
from test_key_one_highlight import click, point
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import AT_100, HEAD, KEYS, body_lines, last_line


def titled(shown, title=HEAD):
    """Whether `shown`'s header names `title` and nothing more, before its clock."""
    return re.fullmatch(rf"{re.escape(title)} +\d\d:\d\d", shown[0]) is not None


def settled(term, rows, *keys, body=AT_100, title=HEAD):
    """`keys` pressed, `term`'s lines plain once titled `title` alone over `body` and KEYS, the
    highlight resting on `rows`."""
    if keys:
        term.keys(*keys)
    reads = []
    term.wait(lambda _: reads.append(read(term.screen(colours=True))) or (
        titled(reads[-1][0], title), reads[-1][1], body_lines(reads[-1][0]),
        last_line(reads[-1][0])) == (True, rows, body, KEYS))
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

    def test_enter_and_a_click_off_a_rows_mark_change_nothing_and_p_opens_the_models(self):
        written = self.config.read_bytes()
        term = self.open()
        shown = settled(term, AT_100[3:4])
        bolt, gale, crux = (shown.index(AT_100[at]) + 1 for at in (7, 8, 11))
        settled(term, AT_100[4:5], "Enter", "Down")
        # on Bolt's name, the keys' highlight on the orchestrator above it: ↓ still moves from there
        term.type(click(4, bolt))
        settled(term, AT_100[7:8], "Down")
        term.type(click(4, bolt) + click(100, bolt))
        settled(term, AT_100[8:9], "Enter", "Down")
        settled(term, AT_100[7:8], "Up")
        # on gale's name, Bolt lit: the pointer then moving within it lights gale
        term.type(click(4, gale) + point(5, gale))
        settled(term, AT_100[8:9])
        term.type(click(1, crux))
        term.wait(lambda _: read(term.screen(colours=True))[1] == ["□" + AT_100[11][1:]])
        term.type(click(1, crux))
        settled(term, AT_100[11:12])
        self.assertEqual(self.config.read_bytes(), written)
        term.keys("p")
        term.wait(lambda screen: titled(lines(screen), f"{HEAD} · models"))
        settled(term, AT_100[11:12], "Escape")

    def test_a_click_answered_after_the_page_turns_is_on_what_it_draws_then(self):
        # 40 by 35 cells: 29 folded lines, Bolt lit at the top and echo, the last row, at the foot;
        # the pointer onto echo turns the page on to the note's last line, so a click read with it
        # at Bolt's mark is answered on echo's last line, outside its mark
        term, title = self.open((40, 35)), "agentkit · your runs · new seats"
        settled(term, FOLDED[4:8], body=FOLDED[:29], title=title)
        shown = settled(term, FOLDED[14:18], "Down", "Down", body=FOLDED[:29], title=title)
        bolt, echo = (shown.index(FOLDED[at]) + 1 for at in (14, 25))
        term.type(point(4, echo) + click(1, bolt))
        settled(term, FOLDED[25:28], body=FOLDED[13:], title=title)

    def test_enter_and_a_click_off_a_rows_mark_keep_the_model_lists_note(self):
        self.home.write(".agentkit/state/boards.json", boards())
        akconfig.write(self.home, MODELS, orchestrator="nova", workers=["bolt"],
                       reviewers=["crux"], settings={"companies": ["Acme"], "models_off": [
                           "acme-max-5", "acme-mid-5", "bolt-3", "crux-2"]})
        term = self.open()
        term.wait(lambda screen: titled(lines(screen)) and "p models" in screen)
        term.keys("p")
        term.wait(lambda screen: titled(lines(screen), f"{HEAD} · models")
                  and "□ Acme Mid 5" in screen and "0 models on" in screen)
        (self.home.path / ".agentkit/config.tmp").mkdir()    # the list's save as it closes fails
        term.keys("Escape")
        shown = lines(term.wait(lambda screen: titled(lines(screen)) and "config:" in screen))
        row = next(at for at, line in enumerate(shown, 1) if line.startswith("● "))
        term.keys("Enter")
        # the pointer then onto `p models`: its item lit, no row
        term.type(click(4, row) + point(KEYS.index("p models") + 1, shown.index(KEYS) + 1))
        reads = []
        term.wait(lambda _: reads.append(read(term.screen(colours=True)))
                  or reads[-1][1] == [KEYS] and titled(reads[-1][0]))
        self.assertEqual(body_lines(reads[-1][0]), body_lines(shown))


if __name__ == "__main__":
    unittest.main()
