"""The line naming a seat's crew names each role, then the models in it.

`build`, then `review`, each followed by the models in it at the effort each runs that role at
(`low + high` where a run draws one of two), joined by `, `, the roles three cells apart; one
`build and review:` where both hold the same models at the same efforts, in whatever order those
were ticked, and where they differ a model in both named in each; a role nobody is in left out.  It never names the orchestrator, which its row already does, and a seat with
nobody beside its orchestrator opens no such line.  No glyph stands for a role, so the line is the
same in a C locale.  Black-box: `AK_BIN` from a pipe, where every row opens, beside akseat.py's seats.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat

WIDTH = 160
C = {"LANG": "C", "LC_ALL": "C"}
LINES = {"fix-api": "build: Vega low, Fable 5.1 low   review: Fable 5.1 low, Lyra low",
         "same": "build and review: Vega low, Fable 5.1 low",
         "split": "build: Fable 5.1 medium   review: Fable 5.1 high",
         "ticked": "build: Vega low, Fable 5.1 medium + max   review: Vega low, Fable 5.1 low",
         "reticked": "build and review: Fable 5.1 low + high"}


# The owner's picks of 17 and 20 Nov 2026, in their words at menu.crew.
@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheCrewLinePutsRolesFirst(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"opus": {"effort": "low"}, "fable": {"effort": "low"},
                              "vega": {"harness": "codex", "effort": "low"},
                              "lyra": {"harness": "claude", "effort": "low"}})
        Seat(home, "fix-api", record={"workers": ["vega", "fable"], "reviewers": ["fable", "lyra"]})
        Seat(home, "same", record={"workers": ["vega", "fable"]})
        Seat(home, "split", record={"workers": ["fable"], "efforts": {
            "fable": {"effort": "low", "exec_effort": "medium", "review_effort": "high"}}})
        Seat(home, "ticked", record={"workers": ["vega", "fable"],
                                     "role_choices": {"executor": {"fable": ["medium", "max"]}}})
        Seat(home, "reticked", record={"workers": ["fable"], "role_choices": {
            "executor": {"fable": ["low", "high"]}, "reviewer": {"fable": ["high", "low"]}}})
        Seat(home, "calm", record={"workers": []})        # names nobody beside its orchestrator
        cls.menus = {}
        for name, locale in (("utf-8", {}), ("C", C)):
            done = home.ak(input="\n", env={"COLUMNS": str(WIDTH), **locale})
            assert done.code == 0, done.err
            cls.menus[name] = done.out

    def under(self, menu, name):
        """The line under `name`'s row on that menu."""
        lines = [line.rstrip() for line in self.menus[menu].splitlines()] + [""]
        at = next((n for n, line in enumerate(lines) if re.match(rf"[›> ] +\d+ +{name} ", line)),
                  None)
        self.assertIsNotNone(at, "\n".join(lines))
        return lines[at + 1]

    def test_each_role_names_its_models_and_never_the_orchestrator(self):
        for menu in self.menus:
            for name, line in LINES.items():
                self.assertEqual(self.under(menu, name).strip(), line, (menu, name))

    def test_a_seat_with_nobody_beside_its_orchestrator_opens_no_crew_line(self):
        for menu in self.menus:
            self.assertRegex(self.under(menu, "calm"), r"^$|^[›> ] +\d+ +")   # the gap, or a row


if __name__ == "__main__":
    unittest.main()
