"""A session's own bar has the options of its row on the main screen, and a click presses them.

The owner, 25 Dec 2026, of `pause`, `models`, `first` and `close`: "right now, I have to go into the
menu and from there press the buttons, but would be great to do it in both ways like inside of the
session, be able to press the buttons".  A mark is turned there; `models` opens over the session
(tests/test_a_session_s_models_open_over_it.py), `stop` on a bar written before it asked there
has its own screen (tests/test_a_session_is_stopped_from_its_own_bar.py), and leaving either is
back in the session.
Black-box: `AK_BIN` from outside through tests/fixtures/akbin.py; it fails against `/bin/false`.
"""

import fcntl
import json
import re
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, SOCKET, Home, boxable
from fixtures.akseat import Seat
from fixtures.akterm import Terminal

# The installed ak, which `play` starts a tick of: a real one would sweep this machine's /tmp.
TICK = "import pathlib, sys\n(pathlib.Path.home() / 'tick').write_text(' '.join(sys.argv[1:]))\n"


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASessionsBarPressesItsOptions(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, ["opus"])
        home.write(".local/bin/ak", TICK)
        home.write(".agentkit/state/plan-docs.md", "- [x] the docs read\n")
        for name, screen in (("acme", "claude-working-pane.txt"), ("docs", "claude-prompt-pane.txt")):
            Seat(home, name, screen=screen, record={"created": int(time.time()) - 900})
        self.assertEqual(home.tick().code, 0)

    def attach(self, name, columns=140):
        self.term = Terminal(self.home, "-L", SOCKET, "attach-session", "-t", f"={name}:",
                             size=(columns, 24), program=REAL_TMUX)

    def bar(self, name, *says):
        """The bar's two lines once `name`'s own is up and they have each of `says`."""
        def up(screen):
            top, keys = screen.splitlines()[-2:] if screen.count("\n") > 1 else ("", "")
            return (keys.endswith("↑  ↓  menu") and name in top
                    and all(said in top + keys for said in says))
        return self.term.wait(up, bound=60).splitlines()[-2:]

    def click(self, word):
        """A left click on `word` of the bar, after a middle one, which nothing binds there: tmux
        takes a left press within 300 ms of another for a double click's."""
        lines = self.term.screen().splitlines()
        row = next(n for n in (len(lines) - 1, len(lines)) if word in lines[n - 1])
        at = f"{lines[row - 1].rindex(word) + 1};{row}"
        self.term.type("".join(f"\x1b[<{button};{at}{end}" for button in (1, 0) for end in "Mm"))

    def older(self, name):
        """That seat's bar as one written before its `stop` asked there: no question."""
        self.assertEqual(self.home.tmux("set-option", "-u", "-t", f"={name}:", "@ak_asks").code, 0)

    def marks(self, name):
        record = json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())
        return {key for key in ("seat_paused", "seat_first") if record.get(key)}

    def test_its_marks_are_turned_in_the_session(self):
        self.attach("acme")
        top, keys = self.bar("acme", "● working")
        self.assertTrue(keys.endswith("║ pause  models  □ first  stop   ↑  ↓  menu"), keys)
        self.assertNotIn("models", top)

        def starts(keys):
            return [word.start() for word in re.finditer("[a-z↑↓]+", keys)]
        for word, says, marks in (("pause", ("║ paused", "▸ play"), {"seat_paused"}),
                                  ("first", ("║ paused", "■ first"), {"seat_paused", "seat_first"}),
                                  ("play", ("● working", "║ pause "), {"seat_first"}),
                                  ("first", ("● working", "□ first"), set())):
            self.click(word)
            self.assertEqual(starts(self.bar("acme", *says)[1]), starts(keys))  # none moves
            self.assertEqual(self.marks("acme"), marks)
        self.assertEqual((self.home.path / "tick").read_text(), "watch")
        for _ in range(2):      # the second on a bar that lags, its word `pause` still
            self.assertEqual(self.home.ak("orch", "press", "acme", "pause").code, 0)
        self.assertEqual(self.marks("acme"), {"seat_paused"})

    def test_a_press_shows_before_the_session_is_looked_at_again(self):
        """That look reads its runs: beside 17,500 of them a press showed after 4 to 27 seconds."""
        self.attach("acme")
        self.bar("acme", "● working", "║ pause ")
        with (self.home.path / ".agentkit/state/seat-acme.announce").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.click("pause")
            self.bar("acme", "● working", "▸ play")
        self.bar("acme", "║ paused", "▸ play")

    def test_models_and_stop_open_their_screens_and_come_back_to_the_session(self):
        self.term = Terminal(self.home, size=(140, 24))
        self.term.wait("esc leave", bound=60)
        self.term.keys("1")
        self.bar("acme", "stop")
        self.older("acme")
        for word, opens in (("models", "esc close"), ("stop", "Stop acme and everything it runs?")):
            self.click(word)
            self.term.wait(opens)
            self.term.keys("Escape")
            self.term.wait(lambda screen: opens not in screen and "┌" not in screen)   # box and all
            self.bar("acme", "stop")
        self.click("stop")
        self.term.wait("› ✓ Keep")
        self.term.keys("Down", "Enter")
        self.term.wait(lambda screen: "esc leave" in screen and "acme" not in screen, bound=60)

    def test_close_ends_a_finished_session_unasked(self):
        self.attach("docs")
        self.bar("docs", "✓ done", "□ first  close")
        self.click("close")
        self.term.wait(lambda screen: "esc leave" in screen and "docs" not in screen, bound=60)

    def test_close_never_presses_the_row_a_kept_stop_left_lit(self):
        self.term = Terminal(self.home, size=(140, 24))
        self.term.wait("esc leave", bound=60)
        self.term.keys("1")
        self.bar("acme", "stop")
        self.older("acme")
        self.click("stop")
        self.term.wait("Stop acme and everything it runs?")
        self.term.keys("Escape")
        self.bar("acme", "stop")
        Seat(self.home, "late")      # made since the menu last read its list
        self.home.write(".agentkit/state/plan-late.md", "- [x] the docs read\n")
        self.assertEqual(self.home.tick().code, 0)
        self.home.tmux("switch-client", "-t", "=late:")
        self.bar("late", "✓ done", "close")
        self.click("close")
        alive = "list-sessions", "-F", "#{session_name}"
        self.term.wait(lambda _: self.home.tmux(*alive).out.split() == ["acme", "docs"], bound=60)

    def test_esc_leaves_the_main_screen_while_first_is_still_weighed(self):
        self.term = Terminal(self.home, size=(140, 24))
        with (self.home.path / ".agentkit/state/front.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.term.press("acme", "first")
            self.term.wait("■ first")
            self.term.keys("Escape")
            self.assertEqual(self.term.exit_code(), 0)

    def test_the_arrows_go_to_the_sessions_beside_it_and_menu_to_the_main_screen(self):
        Seat(self.home, "late")
        self.assertEqual(self.home.tick().code, 0)
        self.attach("acme", 30)     # a phone's: the buttons that fit, whole
        _, keys = self.bar("acme")
        self.assertEqual(keys.strip(), "□ first  stop   ↑  ↓  menu")
        # The leading blank belongs to the arrow, even next to an unconfirmed close.
        for arrow, name in (("↓", "docs"), (" ↓", "late"), ("↑", "docs"), (" ↑", "acme"),
                            ("↑", "late"), ("↓", "acme")):
            self.click(arrow)
            self.bar(name)
        self.click("menu")
        self.term.wait(lambda screen: "esc leave" in screen and any(
            line.startswith("›") and "acme" in line for line in screen.splitlines()))


if __name__ == "__main__":
    unittest.main()
