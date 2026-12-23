"""On 40 cells `c` says `a apply to current sessions` whole and its list keeps `c`'s header, and a
page reads `agentkit · add a subscription`, the clock whole: a name too wide sheds where you came
from before it is cut, and takes it back once the terminal is wide enough.
Black-box; fails against /bin/false.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from fixtures.akscreen import ENV, lines
from test_key_defaults_apply_to_all import CALM, MODELS

NARROW = re.compile(r"agentkit · add a subscription +\d\d:\d\d$")
WIDE = re.compile(r"agentkit · config · add a subscription +\d\d:\d\d$")


class NarrowHeaderKeepsWhereYouAre(unittest.TestCase):
    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_on_40_cells_a_page_sheds_where_you_came_from_whole(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")
        akconfig.write(home, MODELS, workers=["fable"], reviewers=["astra"])
        Seat(home, "acme-api", model="fable", record=CALM)
        term = Terminal(home, size=(40, 30), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        headed = lambda pat: lambda screen: pat.match(lines(screen)[0])
        term.wait("c config")
        term.keys("c")
        term.wait(lambda screen: "  a apply to current sessions   esc back" in lines(screen))
        term.keys("a")
        self.assertRegex(lines(term.wait("Already up to date"))[0], r"^agentkit · config +\d\d:\d\d$")
        term.keys("Escape", "Escape", "Down", "Down", "Down", "Down", "Enter")
        term.wait("+ add a subscription")
        term.keys("Down", "Down", "Enter")
        for width, header in [(40, NARROW), (100, WIDE), (40, NARROW)]:
            term.resize(width, 30)
            term.wait(headed(header))


if __name__ == "__main__":
    unittest.main()
