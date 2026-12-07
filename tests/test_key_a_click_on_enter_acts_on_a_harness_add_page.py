"""A click on the Enter item of a harness's add page (`⏎ open`, `⏎ log in`, `⏎ add`) does what
Enter does on the highlighted row.

The owner (10 Nov 2026), of a cell lit under the pointer: "it looks and feels like you can press
it, but you cant."  `config · add a subscription · <harness>` lights its Enter key-line item as
every screen does, and a click on it now opens the highlighted model's efforts and adds the
highlighted effort as Enter does.  Black-box: `AK_BIN`'s menu in a terminal
(tests/fixtures/akterm.py), the home, fakes and keys of
tests/test_key_lists_name_what_enter_does.py up to OpenCode's page on `MiMo V2.6 Pro`, clicks
typed as SGR reports with no pointer move before them; judged by what the terminal shows and
config.toml.  This test fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from test_key_lists_name_what_enter_does import on, open_opencode
from test_key_lists_space_marks_enter_picks import lines
from test_key_one_highlight import click
from test_key_subscriptions_page import PAGE, title


def cell(screen, text):
    """(column, row) of `text` on `screen`, counted from 1 as the terminal counts."""
    row, line = next((number, line) for number, line in enumerate(lines(screen), 1)
                     if text in line)
    return line.index(text) + 1, row


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ClickOnEnterActsOnHarnessAddPage(unittest.TestCase):
    def test_clicking_enter_key_opens_efforts_and_adds_model(self):
        home, term, shown = open_opencode(self)
        term.type(click(*cell(shown, "⏎ open")))
        shown = on(term, "  none", "add")
        self.assertIn("  effort", lines(shown))
        term.type(click(*cell(shown, "⏎ add")))
        term.wait(lambda screen: title(screen) == PAGE)
        self.assertIn("mimo/mimo-v2.6-pro",
                      [entry["model"] for entry in akconfig.read(home)["models"].values()])


if __name__ == "__main__":
    unittest.main()
