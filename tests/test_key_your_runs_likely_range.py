"""On `config · your runs` each row's `went live` is followed by the range its true rate likely
lies in, in whole percents: the Wilson score interval at 95% of its tasks that went live among its
tasks, so 20 of 40 read `50%` and `35–65`, 200 of 400 `50%` and `45–55`; a row that says no
`went live` says no range, and one line of the note under the tables says what the range is.
Black-box: `AK_BIN` in a terminal, as tests/test_key_your_runs_screen.py opens it, over TEAMS,
with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akboards import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, WENT_LIVE, home_of

# The team now (nova orchestrating, bolt building, crux reviewing) 40 tasks, 20 live; gale
# building 400 under crux, 200 live; and echo reviewing 20 of gale's, so under the builder in
# use none: listed for its 20 tasks, it counts no task here
TEAMS = [("now", 40, 20, {}), ("gale", 400, 200, {"executor": "gale", "executor_effort": "high"}),
         ("echo", 20, 10, {"reviewer": "echo", "executor": "gale", "executor_effort": "high"})]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsLikelyRange(unittest.TestCase):
    def test_went_live_says_its_likely_range(self):
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        term = Terminal(home, size=(100, 40), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        shown = lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s))

        def row(name):
            """The words after the mark and `name` on its row's line."""
            return next(line[2 + len(name):].split() for line in shown
                        if line[2:].startswith(f"{name} "))
        self.assertEqual({name: row(name)[:3] for name in (f"{NOVA} high", "Bolt 3 max",
                                                           "gale high", "Crux 2[ medium")},
                         {f"{NOVA} high": ["40", "50%", "35–65"],
                          "Bolt 3 max": ["40", "50%", "35–65"],
                          "gale high": ["400", "50%", "45–55"],
                          "Crux 2[ medium": ["40", "50%", "35–65"]})
        self.assertEqual(row("echo medium"), ["0"])
        self.assertTrue(any(WENT_LIVE in line for line in shown), shown)


if __name__ == "__main__":
    unittest.main()
