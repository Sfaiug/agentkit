"""On a page `c` opens, a row the pointer lights stays under it, though its key line wraps.

docs/cli-design.md, Keys: "The pointer lights what a click acts on".  At 27×13 on
`config · machines`, the keys on a stand-in Enter does nothing on, the pointer lights
`+ add a machine`, the key line naming `⏎ open` and wrapping onto a second line; every row
stays on its line.  At 23×19 without UTF-8 on `config · models`, a click on `Claude Code` opens its
list, the key line wrapping onto four lines, and the page stays on the screen: a click on
`Opus 4.6` there takes it in beside `Fable 5.1`.  Black-box on `AK_BIN` over
faked harnesses (tests/fixtures/fakeadapter.py), the
pointer typed as the SGR reports a terminal sends (tests/test_key_one_highlight.py's).  This
test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_features_screen import steady
from test_key_one_highlight import click, point
import test_key_the_home_is_picked_on_the_machines_page as machines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARowThePointerLightsStaysUnderIt(unittest.TestCase):
    setUp = machines.TheHomeIsPickedOnTheMachinesPage.setUp
    told = machines.TheHomeIsPickedOnTheMachinesPage.told

    def test_a_row_wrapping_the_key_line_stays(self):
        self.told("acme-mini", "no")
        self.term = Terminal(self.home, env={"NO_COLOR": "1"})
        self.term.open("Machines")
        steady(self.term, "+ add a machine")
        self.term.resize(27, 13)
        self.term.keys(*["Down"] * 4, "Up")     # the last row on the page, the keys above it
        shown = steady(self.term, lambda screen: len(screen.splitlines()[1]) == 27
                       and "› acme-mini" in screen).splitlines()
        row = next(number for number, line in enumerate(shown, 1) if "+ add a machine" in line)
        self.term.type(point(5, row))
        lit = steady(self.term, lambda screen: "› + add a machine" in screen
                     and "⏎ open" in screen).splitlines()
        # each row's line as it was, but for the `›` that moved to the lit one
        self.assertEqual([line[2:] for line in lit[2:row]], [line[2:] for line in shown[2:row]])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AListAClickOpensStaysOnTheScreen(unittest.TestCase):
    def test_a_choice_clicked_in_a_list_a_click_opened_is_taken(self):
        home = Home()
        self.addCleanup(home.close)
        fakes = fakeadapter.install(home, claude="pass", codex="pass")
        fakes["claude"].answer("models", "\n".join(
            f"claude-{model}\t{label}\tlow medium high xhigh max" for model, label in (
                ("fable-5-1", "Fable 5.1"), ("opus-4-6", "Opus 4.6"),
                ("sonnet-4-6", "Sonnet 4.6"), ("haiku-4-5", "Haiku 4.5"))))
        akconfig.write(home, {"fable": "claude", "astra": "codex"})
        term = Terminal(home, env={"NO_COLOR": "1", "LANG": "C", "LC_ALL": ""})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        steady(term, "esc leave")
        term.keys("c")
        steady(term, "> Fable 5.1")
        term.keys("Down", "Down", "Down")
        steady(term, "> Models")
        term.keys("Enter")
        steady(term, "> Claude Code")
        term.resize(23, 19)
        shown = steady(term, lambda screen: "> Claude Code" in screen
                       and len(screen.splitlines()[1]) == 23).splitlines()
        term.type(click(3, next(number for number, line in enumerate(shown, 1)
                                if line.startswith("> Claude Code"))))
        opened = steady(term, lambda screen: "enter close" in screen
                        and "- Opus 4.6" in screen).splitlines()
        self.assertTrue(opened[0].startswith("agentkit"), opened)   # the header on its row
        term.type(click(5, next(number for number, line in enumerate(opened, 1)
                                if "- Opus 4.6" in line)))
        steady(term, "# Opus 4.6")
        self.assertLessEqual({"claude-fable-5-1", "claude-opus-4-6"},
                             {entry["model"] for entry in akconfig.read(home)["models"].values()})


if __name__ == "__main__":
    unittest.main()
