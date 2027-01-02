"""Your runs distinguishes no false alarm from too few findings, even with issues on every task."""

import re
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_your_runs_screen import your_runs_drawn


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DeliveryReviewStatistics(unittest.TestCase):
    def test_false_alarms_among_twenty_findings_or_more(self):
        teams = [(name, 20, 0, {"reviewer": name}) for name in ("crux", "echo", "gale")]
        outcomes = ["conceded", "dropped", "conceded"] + ["upheld"] * 4
        findings = [(f"fix-crux-{n}", outcome) for n, outcome in enumerate(outcomes)]
        findings += [(f"fix-echo-{n}", "upheld") for n in range(7)]
        findings += [(f"fix-{name}-{n}", None) for name, handed in (
            ("crux", 20), ("echo", 20), ("gale", 19)) for n in range(handed)]
        home = home_of(teams, findings=findings)
        self.addCleanup(home.close)
        term = Terminal(home, size=(120, 40), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.open("Your runs")
        shown = lines(term.wait(your_runs_drawn))
        head, *rows = shown[next(n for n, line in enumerate(shown) if "false alarms" in line):][:4]
        self.assertEqual([re.split("   *", line)[-5:-3] for line in (head, *rows)], [
            ["issues", "false alarms"], ["4.0", "15%"], ["4.0", "0%"], ["4.0", "–"]])


if __name__ == "__main__":
    unittest.main()
