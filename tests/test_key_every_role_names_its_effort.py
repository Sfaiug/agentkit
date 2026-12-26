"""Every role's model is named with the effort the seat runs it at, as line one of its bar names
its orchestrator: on its menu row, above the keys when highlighted, and on line two of its
bar.

The seat's record runs its orchestrator, executor and reviewer each at an effort of its own,
none of them config.toml's.  Each model is named under each role it is in, at the effort it runs
that role at; one running at `none` is named alone.  Black-box: the program `AK_BIN` names runs
in a person's terminal (tests/fixtures/akterm.py) beside seats of tests/fixtures/akseat.py, the
bar written by `ak orch why`, as in test_key_bar_names_effort.py.
"""

import re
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
KEY = "Ctrl-b ↑↓  sessions   Ctrl-b m  menu"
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
        bar = Terminal(home, "orch", "fix-api", size=(160, 30))
        bar.wait("fix-api")
        done = home.ak("orch", "why", "fix-api")
        assert done.code == 0, done.err
        cls.bar = [line.rstrip() for line in bar.wait(
            lambda screen: screen.rstrip().endswith(KEY)).rstrip("\n").split("\n")[-2:]]

    def test_the_menu_row_names_the_orchestrator_at_its_effort(self):
        self.assertRegex(words(self.row), r"^ \d+ fix-api Opus 5\.5 xhigh ")

    def test_the_line_above_the_keys_names_each_builder_and_reviewer_at_its_effort(self):
        self.assertEqual(self.under, (
            "       fix-api         build   Opus 5.5 medium, Fable 5.1 low",
            "       Opus 5.5 xhigh  review  Fable 5.1 low, Opus 5.5 low, Haiku 4.5"))

    def test_line_two_of_the_bar_names_each_builder_and_reviewer_at_its_effort(self):
        self.assertIn(" fix-api   Opus 5.5 xhigh   ", self.bar[0])
        self.assertRegex(self.bar[1], rf"^ *{re.escape(CREW)} +{KEY}$")


if __name__ == "__main__":
    unittest.main()
