import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.akscreen import ENV, lines
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import home_of
from test_key_your_runs_screen import TEAMS, body_lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsSaysMissedAsks(unittest.TestCase):
    def test_heading_and_note_say_missed_asks(self):
        home = home_of(TEAMS)
        self.addCleanup(home.close)
        term = Terminal(home, env=ENV)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400", server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        body = body_lines(lines(term.wait(lambda s: "esc back" in s and "REVIEWER" in s)))
        heading = next(line for line in body if line.startswith("ORCHESTRATOR"))
        note = "\n".join(body).rsplit("\n\n", 1)[-1]
        self.assertIn("missed asks", heading.split("  "))
        self.assertIn("missed asks: what you asked for that a finished job lacked, per check", note)
        self.assertNotIn("left out", heading + "\n" + note)


if __name__ == "__main__":
    unittest.main()
