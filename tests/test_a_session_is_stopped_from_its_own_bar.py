"""`stop` on a session's bar, and `Ctrl-b x`, ask in line two of that bar whether to stop it.

The owner, 25 Dec 2026: "I guess we could do control B and X to close the session, and if the
session is already done, then it closes instantly and if it's not then then it asks the user".
A click on `stop it`, Enter or `y` stop it as the main menu's `stop` does, and its client has that
menu; any other key or click keeps it going, typed into nothing.  Only the client that asked sees
the question, drawn as it asks and for as long as it is held.  Black-box: `AK_BIN` from outside
through tests/fixtures/akbin.py; it fails against `/bin/false`.
"""

import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.akseat import Seat
from fixtures.akterm import Terminal

ASKS = " Stop acme? 8 of 11 are still open.   stop it   keep going"
BUTTONS = "║ pause  models  □ first  stop   ↑  ↓  menu"


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASessionIsStoppedFromItsOwnBar(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])
        home.write(".agentkit/state/plan-acme.md", "- [x] built\n" * 3 + "- [ ] to build\n" * 8)
        for name in ("beta", "docs"):
            home.write(f".agentkit/state/plan-{name}.md", "- [x] the docs read\n")
        self.seats = {name: Seat(home, name, screen=f"claude-{screen}-pane.txt",
                                 record={"created": int(time.time()) - 900})
                      for name, screen in (("acme", "working"), ("beta", "working"),
                                           ("docs", "prompt"), ("web", "question"))}
        self.assertEqual(home.tick().code, 0)
        # tmux draws a bar again on its own every 15 seconds: here the key itself has to
        self.assertEqual(home.tmux("set-option", "-g", "status-interval", "0").code, 0)

    def attach(self, name):
        return Terminal(self.home, "-L", SOCKET, "attach-session", "-t", f"={name}:",
                        size=(120, 24), program=REAL_TMUX)

    def two(self, term, end):
        """Line two, the bar's last, once it ends in `end`."""
        return term.wait(lambda screen: screen.splitlines()[-1].endswith(end),
                         bound=60).splitlines()[-1]

    def click(self, term, word, row=24):
        """A left click on `word` of that row, or on its first column, clear of a double click,
        released as a hand does, once the press has drawn what it opens."""
        time.sleep(0.35)
        at = f"{term.screen().splitlines()[row - 1].rindex(word) + 1 if word else 1};{row}"
        term.type(f"\x1b[<0;{at}M")
        time.sleep(0.2)
        term.type(f"\x1b[<0;{at}m")

    def gone(self, term, name):
        """The main screen once the session `name` has ended."""
        alive = "list-sessions", "-F", "#{session_name}"
        term.wait(lambda screen: "esc leave" in screen and name not in screen
                  and name not in self.home.tmux(*alive).out.split(), bound=60)

    def test_it_asks_where_it_was_pressed_and_any_other_key_or_click_keeps_it_going(self):
        term = self.attach("acme")
        buttons = self.two(term, BUTTONS)
        for ask, keep in ((lambda: self.click(term, "stop"), lambda: term.keys("q")),
                          (lambda: term.keys("C-b", "x"), lambda: self.click(term, None, 3)),
                          (lambda: self.click(term, "stop"), lambda: self.click(term, None)),
                          (lambda: self.click(term, "stop"),
                           lambda: self.click(term, "1 other seat", 23)),
                          (lambda: term.keys("C-b", "x"), lambda: self.click(term, "   keep going")),
                          (lambda: self.click(term, "stop"),
                           lambda: self.click(term, "keep going"))):
            ask()
            self.assertEqual(self.two(term, ASKS), ASKS)
            for row in (23, 3, 24):     # the bar's first line, the pane, the question itself
                term.type(f"\x1b[<35;34;{row}M")
            time.sleep(0.5)     # a release, the pointer passing or nothing keeps it
            self.assertEqual(term.screen().splitlines()[-1], ASKS)
            keep()
            self.two(term, buttons)
        self.assertNotIn("q", self.seats["acme"].typed())
        # A seat with a record and a bar, opened by hand without the launch mark.
        self.assertEqual(self.home.tmux("set-option", "-u", "-t", "=acme:", "@ak_orch").code, 0)
        term.keys("C-b", "x")
        self.two(term, ASKS)
        for width, said in ((57, " Stop acme?   stop it   keep going"),
                            (33, " Stop?   stop it   keep going")):
            term.resize(width, 24)
            self.assertEqual(self.two(term, said), said)
        term.keys("y")
        self.gone(term, "acme")

    def test_stop_it_stops_one_that_is_not_done_and_a_done_one_closes_unasked(self):
        term = Terminal(self.home, size=(120, 24))
        term.wait("esc leave", bound=60)
        for name, row in (("beta", "2"), ("docs", "2")):
            term.keys(row)
            self.two(term, BUTTONS if name == "beta" else "close  ↑  ↓  menu")
            if name == "beta":
                self.click(term, "stop")
                self.two(term, " Stop beta?   stop it   keep going")    # no line open
                self.click(term, "t   keep going")    # the last letter of `stop it`
            else:
                term.keys("C-b", "x")
            self.gone(term, name)

    def test_only_the_client_that_asked_sees_it_while_it_is_held_and_enter_stops_it(self):
        asking, other = self.attach("beta"), self.attach("beta")
        buttons = self.two(other, BUTTONS)
        self.click(asking, "stop")
        self.two(asking, " Stop beta?   stop it   keep going")
        time.sleep(0.5)
        self.assertEqual(other.screen().splitlines()[-1], buttons)
        self.seats["beta"].show("claude-prompt-pane.txt")     # done, its client's keys still held
        self.assertEqual(self.home.ak("orch", "why", "beta").code, 0)
        self.two(other, "close  ↑  ↓  menu")
        self.two(asking, " Stop beta?   stop it   keep going")
        asking.keys("Enter")
        self.gone(asking, "beta")

    def test_in_a_session_no_seat_is_in_the_key_stays_tmuxs_own(self):
        self.assertEqual(self.home.tmux("new-session", "-d", "-s", "plain", "sleep 600").code, 0)
        term = self.attach("plain")
        term.wait("[plain]", bound=60)
        term.keys("C-b", "x")
        term.wait("kill-pane 0? (y/n)")


if __name__ == "__main__":
    unittest.main()
