"""`stop` on a session's bar, and `Ctrl-b x`, ask in line two of that bar whether to stop it.

The owner, 25 Dec 2026: "I guess we could do control B and X to close the session, and if the
session is already done, then it closes instantly and if it's not then then it asks the user".
A click on `stop it`, or ← and Enter, stops it as the main menu's `stop` does, and its client has
that menu; Enter alone, any other key or click keeps it going, typed into nothing, so a line meant
for the session never stops it.  Only the client that asked sees the question, drawn as it asks and
for as long as it is held.  Black-box: `AK_BIN` from outside through tests/fixtures/akbin.py; it
fails against `/bin/false`.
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

ASKS = " Stop acme? 8 of 11 are still open.   stop it  [keep going]"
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
        # a server from before, whose `y` stopped the session
        self.assertEqual(home.tmux("bind-key", "-T", "ak-stop", "y", "kill-session").code, 0)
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

    def test_it_asks_where_it_was_pressed_and_only_stop_it_ends_the_session(self):
        term = self.attach("acme")
        buttons = self.two(term, BUTTONS)
        lower = self.home.tmux("split-window", "-vdP", "-t", "=acme:", "-F", "#{pane_top}", "sleep 600")
        border = int(lower.out)    # the pane's zero-based top is the border's one-based row
        tty = self.home.tmux("display-message", "-p", "-t", "=acme:", "#{pane_tty}").out.strip()
        Path(tty).write_text("\x1b[?1003h\x1b[?1006h")    # the harness asks for every move
        for ask, keep in ((lambda: self.click(term, "stop"), lambda: term.keys("Enter")),
                          (lambda: self.click(term, "stop"), lambda: term.keys("y")),
                          (lambda: self.click(term, "stop"), lambda: term.keys("q")),  # `Any`'s
                          (lambda: term.keys("C-b", "x"), lambda: self.click(term, None, 3)),
                          (lambda: term.keys("C-b", "x"), lambda: self.click(term, None, border)),
                          (lambda: self.click(term, "stop"), lambda: self.click(term, None)),
                          (lambda: self.click(term, "stop"),
                           lambda: self.click(term, "1 other needs", 23)),
                          (lambda: term.keys("C-b", "x"), lambda: self.click(term, " [keep going]")),
                          (lambda: self.click(term, "stop"),
                           lambda: self.click(term, "keep going"))):
            ask()
            self.assertEqual(self.two(term, ASKS), ASKS)
            for row in (3, border, 23, 24):
                term.type(f"\x1b[<35;34;{row}M")
            time.sleep(0.5)     # a release, the pointer passing or nothing keeps it
            self.assertEqual(term.screen().splitlines()[-1], ASKS)
            keep()
            self.two(term, buttons)
        self.assertNotRegex(self.seats["acme"].typed(), "[qy]")
        # A seat with a record and a bar, opened by hand without the launch mark.
        self.assertEqual(self.home.tmux("set-option", "-u", "-t", "=acme:", "@ak_orch").code, 0)
        term.keys("C-b", "x")
        self.two(term, ASKS)
        for width, said in ((57, " Stop acme?   stop it  [keep going]"),
                            (33, " Stop?   stop it  [keep going]"),
                            (29, " Sto…   stop it  [keep going]")):
            term.resize(width, 24)
            self.assertEqual(self.two(term, said), said)
        term.keys("Left")
        self.two(term, " Sto…  [stop it]  keep going")
        term.keys("y")
        term.wait(lambda screen: "stop it" not in screen.splitlines()[-1], bound=60)
        term.resize(33, 24)
        term.keys("C-b", "x")
        self.two(term, " Stop?   stop it  [keep going]")
        for keys, lit in ((("Up", "Left", "Down"), "[stop it]  keep going"),
                          (("Right",), " stop it  [keep going]"), (("Left",), "[stop it]  keep going")):
            term.keys(*keys)
            self.two(term, f" Stop?  {lit}")
        term.keys("Space")
        self.gone(term, "acme")

    def show(self, name, screen):
        self.seats[name].show(f"claude-{screen}-pane.txt")
        self.assertEqual(self.home.ak("orch", "why", name).code, 0)

    def test_the_bar_decides_even_when_the_menu_last_saw_the_opposite_state(self):
        term = Terminal(self.home, size=(120, 24))
        term.wait("esc leave", bound=60)
        term.keys("1")
        self.two(term, BUTTONS)
        self.click(term, "stop")
        self.two(term, ASKS)
        self.click(term, "t  [keep going]")    # the last letter of `stop it`
        self.gone(term, "acme")
        term.keys("1")
        self.two(term, BUTTONS)
        self.show("beta", "prompt")
        self.two(term, "close  ↑  ↓  menu")
        term.keys("C-b", "x")
        self.gone(term, "beta")
        term.keys("1")
        self.two(term, "close  ↑  ↓  menu")
        self.show("docs", "working")
        self.two(term, BUTTONS)
        self.assertEqual(self.home.tmux("set-option", "-u", "-t", "=docs:", "@ak_asks").code, 0)
        self.click(term, "stop")    # older bar, so the menu asks
        term.wait("Stop docs and everything it runs?")

    def test_only_the_client_that_asked_sees_it_while_it_is_held_and_enter_stops_it(self):
        asking, other = self.attach("beta"), self.attach("beta")
        buttons = self.two(other, BUTTONS)
        self.click(asking, "stop")
        self.two(asking, " Stop beta?   stop it  [keep going]")
        time.sleep(0.5)
        self.assertEqual(other.screen().splitlines()[-1], buttons)
        self.show("beta", "prompt")     # done, its client's keys still held
        self.two(other, "close  ↑  ↓  menu")
        self.two(asking, " Stop beta?   stop it  [keep going]")
        asking.keys("Left", "Enter")
        self.gone(asking, "beta")

    def test_in_a_session_no_seat_is_in_the_key_stays_tmuxs_own(self):
        self.assertEqual(self.home.tmux("new-session", "-d", "-s", "plain", "sleep 600").code, 0)
        term = self.attach("plain")
        term.wait("[plain]", bound=60)
        term.keys("C-b", "x")
        term.wait("kill-pane 0? (y/n)")


if __name__ == "__main__":
    unittest.main()
