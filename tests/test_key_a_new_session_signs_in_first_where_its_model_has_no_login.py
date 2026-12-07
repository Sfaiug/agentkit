"""Enter on the menu's new row, where the orchestrator's harness says it has no login, runs that
harness's `login` on the terminal first: once it signs in, the seat is saved and started; one
that fails, or after which the harness still says no login, saves and starts nothing, and the
row comes back saying so.  A harness giving no answer about its login starts the seat as before,
running no `login`.

A fresh install with Claude signed out got a seat on a program that was not logged in (5 Dec
2026).  Black-box: the program `AK_BIN` names (tests/fixtures/akbin.py), its menu on a terminal
of tests/fixtures/akterm.py, its harnesses tests/fixtures/fakeadapter.py's, whose `auth seat`
says signed out.
"""

import json
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal

ROW_KEYS = "  ⏎ start   tab models   esc back"
SAID = "login did not finish; no session was started"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SignsInFirst(unittest.TestCase):
    """opus, on claude, orchestrates by default; astra, on codex, is the other model."""

    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        akconfig.write(self.home, ["opus", "astra"])
        self.claude = self.fakes["claude"]
        self.claude.answer("auth", "signed out", code=1, given=("seat",))
        self.path = self.home.path / ".agentkit/state/session-fix-api.json"
        self.menu = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.menu.wait("esc leave")
        self.menu.keys("n")
        self.menu.wait(ROW_KEYS)
        self.menu.type("fix-api")
        self.menu.wait("fix-api")

    def started(self):
        """fix-api saved, on opus, and held by tmux."""
        deadline = time.monotonic() + 30
        while not (self.path.exists()
                   and self.home.tmux("has-session", "-t", "=fix-api").code == 0):
            self.assertLess(time.monotonic(), deadline,
                            f"fix-api never started; the terminal shows:\n{self.menu.screen()}")
            time.sleep(0.05)
        self.assertEqual(json.loads(self.path.read_text())["orchestrator"], "opus")
        self.assertTrue(self.claude.calls("interactive"))

    def test_a_login_that_signs_in_is_run_once_then_the_seat_starts(self):
        self.claude.answer("login", "<signing in>", code=None)   # waits on a line typed
        self.menu.keys("Enter")
        self.menu.wait("<signing in>")
        self.assertFalse(self.path.exists())
        self.claude.answer("auth", "signed in", given=("seat",))
        self.menu.keys("Enter")
        self.started()
        self.assertEqual(len(self.claude.calls("login")), 1)

    def test_a_login_that_does_not_sign_in_starts_nothing_and_says_so(self):
        for n, (said, code) in enumerate((("<refused>", 1), ("<still signed out>", 0)), 1):
            with self.subTest(code=code):
                self.claude.answer("login", said, code=code)
                self.menu.keys("Enter")
                # read once it asks: a key typed while ak checks the login is let go
                self.menu.wait(lambda screen: said in screen and "esc back" in screen)
                self.menu.keys("Enter")       # what the login said, read
                self.menu.wait(lambda screen: ROW_KEYS in screen and "fix-api" in screen
                               and SAID in " ".join(screen.split()))
                self.assertEqual(len(self.claude.calls("login")), n)
                self.assertFalse(self.path.exists())
                self.assertEqual(self.claude.calls("interactive"), [])
                self.assertNotEqual(self.home.tmux("has-session", "-t", "=fix-api").code, 0)

    def test_no_answer_about_the_login_starts_the_seat_and_runs_no_login(self):
        self.claude.answer("auth", "", code=2, given=("seat",))
        self.menu.keys("Enter")
        self.started()
        self.assertEqual(self.claude.calls("login"), [])


if __name__ == "__main__":
    unittest.main()
