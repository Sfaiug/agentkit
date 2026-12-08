"""On `config · limits`, moving the pointer off every row leaves the lit limit and its lines under
the rows on the screen, and ← or → typed then steps that limit at once, saved to config.toml; the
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
from test_key_limits_evidence_is_its_table import LIMITS
from test_key_one_highlight import click, lit_rows, point, starts

COLOUR = {"COLORTERM": "truecolor"}
MODELS = limits_key.MODELS
NAMES = limits_key.NAMES
REVIEW_MEANING = LIMITS["review_rounds"][2]
EXECUTOR_MEANING = LIMITS["executor_lines"][2]


def flat(shown):
    """The screen's words, each run of spaces and line ends one space: wrapped words read on."""
    return " ".join(" ".join(plain(line) for line in shown).split())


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

    def limits(self, settings=None):
        """`config · limits` opened from `c`, in a true-colour terminal."""
        akconfig.write(self.home, MODELS, settings=settings)
        self.term = Terminal(self.home, size=(100, 40), env=COLOUR)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys(*["j"] * 7)     # Limits is the eighth row, the two models first.
        self.term.wait("› Limits")
        self.term.keys("Enter")
        return self.calm(lambda shown: any("←→ value" in plain(line) for line in shown)
                         and REVIEW_MEANING in flat(shown))

    def off_to_header(self, shown):
        """Move onto `esc back` so it lights, then onto the header until that light goes out:
        proves the move onto the header was read and drawn."""
        back = self.row(shown, "esc back")
        self.term.type(point(*back))
        on_back = self.calm(lambda s: list(lit_rows(s)) == [back[1]])
        self.term.type(point(8, 1))
        on_header = self.calm(lambda s: not lit_rows(s))
        return on_back, on_header, back

    def test_pointer_on_header_keeps_lit_limit_and_meaning_and_arrows_step_at_once(self):
        shown = self.limits()
        on_back, on_header, back = self.off_to_header(shown)
        for state in (on_back, on_header):
            self.assertIn(limits_key.row(NAMES[0], "◂ 3 ▸", on=True), lines(state))
            self.assertIn(REVIEW_MEANING, flat(state))

        self.term.keys("Right")
        stepped = self.calm(lambda s: limits_key.row(
            NAMES[0], "◂ 4 ▸ default 3", on=True) in lines(s))
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 4)
        self.assertIn(REVIEW_MEANING, flat(stepped))

        # off rows onto blank space above the key line, then ← steps back at once
        self.term.type(point(*back))
        self.calm(lambda s: list(lit_rows(s)) == [back[1]])
        self.term.type(point(1, back[1] - 1))
        on_blank = self.calm(lambda s: not lit_rows(s))
        self.assertIn(limits_key.row(NAMES[0], "◂ 4 ▸ default 3", on=True), lines(on_blank))
        self.assertIn(REVIEW_MEANING, flat(on_blank))

        self.term.keys("Left")
        self.calm(lambda s: limits_key.row(NAMES[0], "◂ 3 ▸", on=True) in lines(s))
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 3)

    def test_pointer_leaving_another_limit_keeps_that_limit_lit_and_esc_click_leaves(self):
        shown = self.limits()
        executor = self.row(shown, NAMES[1])
        self.term.type(point(*executor))
        moved = self.calm(lambda s: limits_key.row(NAMES[1], "◂ 300 ▸", on=True) in lines(s)
                          and EXECUTOR_MEANING in flat(s))

        on_back, on_header, back = self.off_to_header(moved)
        for state in (on_back, on_header):
            self.assertIn(limits_key.row(NAMES[1], "◂ 300 ▸", on=True), lines(state))
            self.assertIn(EXECUTOR_MEANING, flat(state))

        self.term.keys("Right")
        self.calm(lambda s: limits_key.row(NAMES[1], "◂ 400 ▸ default 300", on=True) in lines(s))
        self.assertEqual(akconfig.read(self.home)["executor_lines"], 400)

        # clicking `esc back` returns to `c`, where the header still puts the highlight out
        self.term.type(point(*back))
        self.calm(lambda s: list(lit_rows(s)) == [back[1]])
        self.term.type(click(*back))
        self.calm(lambda s: any("r your runs" in plain(line) for line in s) and starts(s, "›"))
        self.term.type(point(8, 1))
        self.calm(lambda s: not starts(s, "›") and not lit_rows(s))


if __name__ == "__main__":
    unittest.main()
