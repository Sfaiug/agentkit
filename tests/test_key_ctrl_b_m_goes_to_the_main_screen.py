"""Ctrl-b m in a session takes its client back to the main screen, that session's row lit.

The owner, 21 Dec 2026: "When I am in a session and I do ctrl b m I go back to the main menu, the
menu window in a session I dont want anymore."  A client the main screen attached ends, and that
screen is drawn again on the session the client was in, which Ctrl-b Down may have changed; one
attached by hand becomes a main screen, and one Esc leaves either.  Black-box: `AK_BIN` from
outside through tests/fixtures/akbin.py; it fails against `/bin/false`.
"""

import os
import signal
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.akseat import Seat
from fixtures.akterm import Terminal


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class CtrlBMGoesToTheMainScreen(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])
        made = int(time.time()) - 900
        for age, name in enumerate(("acme", "beta")):
            Seat(home, name, screen="claude-prompt-pane.txt", record={"created": made + age})
        self.assertEqual(home.tick().code, 0)       # the server started on no config of ak's

    def inside(self, *names):
        """Wait until the clients on the sessions' server are in those."""
        until = time.monotonic() + 60
        while (now := self.home.tmux("list-clients", "-F", "#{client_session}").out.split()) != [*names]:
            self.assertLess(time.monotonic(), until, now)
            time.sleep(0.02)

    def lit(self, terminal, name):
        """The main screen comes up there on `name`'s row and options."""
        terminal.wait(lambda screen: "esc leave" in screen and any(
            line.startswith("›") and name in line and "models" in line for line in screen.splitlines()))

    def back(self, terminal, name):
        """Ctrl-b m there leaves no client, and `name` is lit."""
        terminal.keys("C-b", "m")
        self.inside()
        self.lit(terminal, name)

    def leave(self, terminal):
        terminal.keys("Escape")
        self.assertEqual(terminal.exit_code(), 0)

    def test_a_session_opened_from_the_main_screen_goes_back_to_it(self):
        terminal = Terminal(self.home)
        terminal.wait("esc leave")
        for key, name in (("1", "acme"), ("2", "beta")):
            terminal.keys(key)
            self.inside(name)
            self.back(terminal, name)
        terminal.keys("1")
        self.inside("acme")
        terminal.keys("C-b", "Down")
        self.inside("beta")
        self.back(terminal, "beta")
        self.leave(terminal)

    def test_a_session_renamed_while_the_client_was_in_it_is_the_one_lit(self):
        terminal = Terminal(self.home)
        terminal.wait("esc leave")
        terminal.keys("2")
        self.inside("beta")
        self.assertEqual(self.home.ak("orch", "rename", "beta", "cove").code, 0)
        self.inside("cove")
        self.back(terminal, "cove")

    def test_a_main_screen_slow_to_come_back_still_lights_its_own_terminal_s_session(self):
        first, slow = Terminal(self.home), Terminal(self.home)
        for terminal, key, open_ in (first, "1", ["acme"]), (slow, "2", ["acme", "beta"]):
            terminal.wait("esc leave")
            terminal.keys(key)
            self.inside(*open_)
        os.kill(slow.program(), signal.SIGSTOP)
        slow.keys("C-b", "m")
        self.inside("acme")
        self.back(first, "acme")
        os.kill(slow.program(), signal.SIGCONT)
        self.lit(slow, "beta")

    def test_a_session_attached_by_hand_goes_to_a_main_screen(self):
        terminal = Terminal(self.home, "-L", SOCKET, "attach-session", "-t", "=beta:", program=REAL_TMUX)
        self.inside("beta")
        self.back(terminal, "beta")
        self.leave(terminal)


if __name__ == "__main__":
    unittest.main()
