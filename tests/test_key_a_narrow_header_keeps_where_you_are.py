"""On 40 cells `c` says `a apply to current sessions` whole and its list keeps `c`'s header, and a
page on 50 `agentkit · add a subscription · OpenCode`, on 40 `agentkit · add a subsc… · OpenCode`,
the clock whole: a name too wide sheds where you came from before it is cut, and takes it back once
the terminal is wide enough.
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

CUT = re.compile(r"agentkit · add a subsc… · OpenCode +\d\d:\d\d$")
NARROW = re.compile(r"agentkit · add a subscription · OpenCode +\d\d:\d\d$")
WIDE = re.compile(r"agentkit · config · add a subscription · OpenCode +\d\d:\d\d$")


class NarrowHeaderKeepsWhereYouAre(unittest.TestCase):
    @unittest.skipUnless(REAL_TMUX, "no tmux installed")
    def test_on_40_cells_a_page_sheds_where_you_came_from_whole(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass", opencode="pass")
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
        self.assertRegex(lines(term.wait("Up to date except builds"))[0], r"^agentkit · config +\d\d:\d\d$")
        term.keys("Escape", *["Down"] * 11, "Enter")     # past each model and Your runs
        term.wait("+ add a subscription")
        term.offers()
        term.keys("Down", "Right", "Enter")     # on the second line: another provider
        for width, header in [(40, CUT), (50, NARROW), (100, WIDE), (40, CUT)]:
            term.resize(width, 30)
            term.wait(headed(header))


if __name__ == "__main__":
    unittest.main()
