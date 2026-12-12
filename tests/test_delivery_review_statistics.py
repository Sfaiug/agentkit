"""Your runs distinguishes no withdrawals from no decided disputes, even with issues on every task."""

import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DeliveryReviewStatistics(unittest.TestCase):
    def test_taken_back_among_decided_disputes(self):
        teams = [(name, 20, 0, {"reviewer": name}) for name in ("crux", "echo", "gale")]
        outcomes = ["conceded", "dropped", "conceded"] + ["upheld"] * 4
        findings = [(f"fix-crux-{n}", outcome) for n, outcome in enumerate(outcomes)]
        findings += [(f"fix-echo-{n}", "upheld") for n in range(7)]
        home = home_of(teams, findings=findings)
        self.addCleanup(home.close)
        term = Terminal(home, size=(40, 60), env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        screen = term.wait(lambda s: "esc back" in s and "REVIEWER" in s)
        # Keep each pair together whether the row folds before or after its issue count.
        shown = lines(screen.replace("  issues ", "\n  issues ")
                      .replace("\n  taken back ", "  taken back ")
                      .replace("  broke later ", "\n  broke later "))
        self.assertEqual([line for line in shown if line.startswith("  issues ")], [
            "  issues 4.0  taken back 3/7",
            "  issues 4.0  taken back 0/7",
            "  issues 4.0  taken back -"])


if __name__ == "__main__":
    unittest.main()
