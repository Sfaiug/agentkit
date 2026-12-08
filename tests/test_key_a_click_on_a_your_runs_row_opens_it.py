"""A click on a row of `config · your runs`, anywhere but its mark, opens that row's model page
as Enter does, and Esc returns to `your runs` with the highlight on that row; a click on the
row's mark flips the page's mark of it as Space does, a second the page back as it opened,
config.toml untouched, and with the highlight hidden a first click on the key line's `⏎ open`
only brings the highlight back.

Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_a_models_page.py's
home and helpers, clicks typed as the SGR reports a terminal sends
(tests/test_key_one_highlight.py's `click`); fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_one_highlight import click, point
import test_key_your_runs_a_models_page as models_page
from test_key_your_runs_a_models_page import BACK, BOLT_WIDE, HEAD, TEAMS, home_of, settled
from test_key_your_runs_highlight import read, rested
from test_key_your_runs_screen import KEYS, body_lines, last_line


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AClickOnAYourRunsRowOpensIt(unittest.TestCase):
    open = models_page.YourRunsAModelsPage.open

    def test_click_on_a_builders_name_opens_its_page_and_esc_returns_to_its_row(self):
        home = home_of(TEAMS)
        written = (home.path / ".agentkit/config.toml").read_bytes()
        term = self.open(home)
        shown, _ = read(term.screen(colours=True))
        body = body_lines(shown)
        bolt = next(line for line in shown if line.startswith("■ Bolt 3 max"))
        row, col = shown.index(bolt) + 1, bolt.index("Bolt 3 max") + 1
        # pointer onto Bolt's row, then click on its name: opens Bolt's page as Enter does
        term.type(point(col, row))
        rested(term, [bolt], body)
        term.type(click(col, row))
        settled(term, [], BOLT_WIDE, BACK, head=f"{HEAD} · Bolt 3 max as builder")
        # Esc returns to Your runs with the highlight on Bolt's row and config.toml untouched
        returned = rested(term, [bolt], body, "Escape")
        self.assertEqual(last_line(returned), KEYS)
        self.assertEqual((home.path / ".agentkit/config.toml").read_bytes(), written)
        # a click on the row's last lit column (past its last number) opens it too
        term.type(click(120, row))
        settled(term, [], BOLT_WIDE, BACK, head=f"{HEAD} · Bolt 3 max as builder")
        returned = rested(term, [bolt], body, "Escape")
        self.assertEqual(last_line(returned), KEYS)
        # with the highlight hidden (pointer on `⏎ open`), a first click there only brings it back
        keys_row, open_col = returned.index(KEYS) + 1, KEYS.index("⏎ open") + 1
        term.type(point(open_col, keys_row))
        settled(term, [KEYS], body, KEYS, head=HEAD)
        term.type(click(open_col, keys_row))
        rested(term, [bolt], body)
        self.assertEqual((home.path / ".agentkit/config.toml").read_bytes(), written)

    def test_click_on_a_builders_mark_still_marks_it_as_space_does(self):
        home = home_of(TEAMS)
        written = (home.path / ".agentkit/config.toml").read_bytes()
        term = self.open(home)
        shown, _ = read(term.screen(colours=True))
        body = body_lines(shown)
        bolt = next(line for line in shown if line.startswith("■ Bolt 3 max"))
        row = shown.index(bolt) + 1
        term.type(point(1, row))
        rested(term, [bolt], body)
        term.type(click(1, row))
        unmarked = "□" + bolt[1:]
        term.wait(lambda _: (got := read(term.screen(colours=True)))[1] == [unmarked]
                  and last_line(got[0]) == KEYS)
        self.assertEqual((home.path / ".agentkit/config.toml").read_bytes(), written)
        # clicking the mark again marks Bolt as the page opened with it
        after, _ = read(term.screen(colours=True))
        term.type(click(1, after.index(unmarked) + 1))
        rested(term, [bolt], body)
        self.assertEqual((home.path / ".agentkit/config.toml").read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
