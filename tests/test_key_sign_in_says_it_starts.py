"""`→ log in again` says which harness it opens on the terminal it gives back, before that harness
draws anything, and then the terminal holds the harness's own lines alone: one that asks
something is seen asking.

The owner (20 Oct 2026): "I just performed a relogin for a claude code window, and it took
forever. This should be snappy and fast and not hang."  A harness can take seconds to draw its
login, and the terminal stood blank meanwhile.  The owner (30 Nov 2026), asked whether an install
or a sign-in should wait under the header rule's moving light as ak's other waits do: "Leave it".
Black-box: the program `AK_BIN` names in a person's terminal (tests/fixtures/akterm.py), its
harnesses the fakes of tests/fixtures/fakeadapter.py, the login asking for a code it waits on;
fails against `/bin/false`.
"""

import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SignInSaysItStarts(unittest.TestCase):
    def test_log_in_again_names_the_harness_it_opens_then_shows_it_alone(self):
        home = Home()
        self.addCleanup(home.close)
        fakeadapter.install(home, claude="pass", codex="pass")["claude"].answer("login", "Code:", None)
        akconfig.write(home, {"fable": "claude", "astra": "codex"})
        # a login ending tomorrow, so `→ log in again` is offered
        home.write(".agentkit/state/logins.json", {"anthropic": {"default": {
            "ends": time.time() + 86400, "checked_at": time.time()}}})
        term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("c config")
        term.keys("c")
        term.wait("› Fable 5.1")
        term.keys("Down", "Down", "Down")        # past 6 Astra and `Models`
        term.wait("› Subscriptions")
        term.keys("Enter")
        term.wait(lambda screen: screen.startswith("agentkit · config · subscriptions")
                  and "[→ log in again]" in screen)
        term.keys("Enter")
        shown = [line.rstrip() for line in term.wait("Code:").split("\n") if line.strip()]
        self.assertEqual(shown, ["Opening Claude Code to log in…", "Code:"])


if __name__ == "__main__":
    unittest.main()
