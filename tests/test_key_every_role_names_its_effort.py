"""Every role's model is named on the menu, its row's and its line's, at the effort the seat runs it.

The seat's record runs its orchestrator, executor and reviewer each at an effort of its own,
none of them config.toml's.  Each model is named under each role it is in, at the effort it runs
that role at; one running at `none` is named alone.  Black-box: the program `AK_BIN` names runs
in a person's terminal (tests/fixtures/akterm.py) beside seats of tests/fixtures/akseat.py.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akscreen import words
from fixtures.akseat import Seat
from fixtures.akterm import Terminal
from test_key_menu_open_line import opened

OPENS = 60      # the first draw looks at every seat, which a loaded host makes slow
CREW = "build: Opus 5.5 medium, Fable 5.1 low   review: Fable 5.1 low, Opus 5.5 low, Haiku 4.5"


# The owner, 5 Nov 2026: "For all roles I want the effort to be displayed just like we have it
# for the orch in sessions right now."
@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EveryRoleNamesItsEffort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"opus": {"effort": "high"}, "fable": {"effort": "low"},
                              "haiku": {"harness": "claude", "model": "claude-haiku-4-5",
                                        "effort": "none"}})
        fakeadapter.install(home, claude="pass")
        Seat(home, "beta", record={"created": 1})
        Seat(home, "fix-api", record={
            "workers": ["opus", "fable"], "reviewers": ["fable", "opus", "haiku"],
            "efforts": {"opus": {"effort": "xhigh", "exec_effort": "medium",
                                 "review_effort": "low"}}})
        menu = Terminal(home, size=(100, 30), env={"TERM": "xterm"})
        cls.row = next(line for line in menu.wait("fix-api", bound=OPENS).split("\n")
                       if " fix-api " in line)
        menu.keys("j")          # the first row's line opens only once the highlight has moved
        _, cls.under = opened(menu.wait(
            lambda screen: any((opened(screen, "fix-api") or ("", ("", "")))[1])), "fix-api")
        menu.keys("Escape")
        menu.exit_code()

    def test_the_menu_row_names_the_orchestrator_at_its_effort(self):
        self.assertRegex(words(self.row), r"^ \d+ fix-api Opus 5\.5 xhigh ")

    def test_the_line_above_the_keys_names_each_builder_and_reviewer_at_its_effort(self):
        self.assertEqual(self.under, (
            "       fix-api         build   Opus 5.5 medium, Fable 5.1 low",
            "       Opus 5.5 xhigh  review  Fable 5.1 low, Opus 5.5 low, Haiku 4.5"))


if __name__ == "__main__":
    unittest.main()
