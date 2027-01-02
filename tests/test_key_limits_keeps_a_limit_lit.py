"""On `config · settings`, moving the pointer off every setting and row leaves the lit one and the
setting's rows on the screen, and a key typed then acts on it at once; the
key line's item under the pointer still lights and takes its click, and leaving the page restores
normal pointer behaviour on `c`.

The owner, 1 Dec 2026: "right now the option exist ont he limits page to not have any of the limits
selcted, thent he page is just empty. I want always one to be selected."  Black-box: the program
`AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py, judged by the screen and config.toml.  This test fails against
`/bin/false`.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import plain
from fixtures.akterm import SERVER, Terminal
import test_key_limits_page as limits_key
import test_key_one_highlight as one_highlight
from test_key_one_highlight import click, lit_rows, point, starts

COLOUR = {"COLORTERM": "truecolor"}
MODELS = limits_key.MODELS


def lines(shown):
    return [plain(line).rstrip() for line in shown]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LimitsKeepsALimitLit(unittest.TestCase):
    rest = one_highlight.OneHighlight.rest
    calm = one_highlight.OneHighlight.calm
    row = one_highlight.OneHighlight.row

    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")

    def settings(self):
        """`config · settings` opened from `c`, in a true-colour terminal."""
        akconfig.write(self.home, MODELS)
        self.term = Terminal(self.home, size=(100, 40), env=COLOUR)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.open("Settings")
        return self.calm(lambda shown: any("␣ choose" in plain(line) for line in shown))

    def off_to_header(self, shown):
        """Move onto `esc back` so it lights, then onto the header until that light goes out:
        proves the move onto the header was read and drawn."""
        back = self.row(shown, "esc back")
        self.term.type(point(*back))
        on_back = self.calm(lambda s: back[1] in lit_rows(s))
        self.term.type(point(8, 1))
        on_header = self.calm(lambda s: back[1] not in lit_rows(s))
        for state in (on_back, on_header):          # all over the key line as it was, lit too
            self.assertEqual(lines(state)[1:back[1] - 1], lines(shown)[1:back[1] - 1])
            self.assertEqual({**lit_rows(state), back[1]: 0}, {**lit_rows(shown), back[1]: 0})
        return back

    def test_pointer_off_a_lit_row_keeps_it_lit_and_space_chooses_it_at_once(self):
        self.settings()
        self.term.keys("Space", "Up")
        back = self.off_to_header(self.calm(lambda s: "› ○ tasks of 201 to 250 lines" in lines(s)))
        self.term.type(point(1, back[1] - 1))       # onto blank space above the key line
        self.term.keys("Space")
        self.calm(lambda s: "› ● tasks of 201 to 250 lines" in lines(s))
        self.assertEqual(akconfig.read(self.home)["executor_lines"], 250)

    def test_pointer_leaving_another_setting_keeps_it_lit_and_esc_click_leaves(self):
        column, row = self.row(self.settings(), "gets  3 ")
        self.term.type(point(column + 6, row))      # lights it, and a press would bring its table
        shown = self.calm(lambda s: row in lit_rows(s) and "  ● tasks of 251 to 300 lines" in lines(s))
        self.term.keys("z")            # an ignored key leaves the rows alone too
        back = self.off_to_header(shown)
        self.term.keys("Down")          # at once: to the setting under it, not back to this one
        shown = self.calm(lambda s: "  ● 6 findings" in lines(s))
        self.term.type(point(*self.row(shown, "waits for me")))     # ↓ off it goes onto its rows
        self.term.keys("Down")
        self.calm(lambda s: "› ● waits for me" in lines(s))
        self.term.keys("Escape")

        # clicking `esc back` leaves `c`, where the header still puts the highlight out on Models
        self.term.type(point(*back))
        self.calm(lambda s: back[1] in lit_rows(s))
        self.term.type(click(*back))
        self.calm(lambda s: any("c config" in line for line in lines(s)))
        self.term.keys("c")
        self.calm(lambda s: any("Your runs" in plain(line) for line in s) and starts(s, "›"))
        self.term.type(point(8, 1))
        self.calm(lambda s: not starts(s, "›") and not lit_rows(s))


if __name__ == "__main__":
    unittest.main()
