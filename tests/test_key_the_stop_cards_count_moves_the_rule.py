"""While the Stop card `x` asks on counts the seat's runs, the header's rule says so: still
before `motion.WAIT`, then its light glides, the card's lines as they were, and once the count
lands the card says how many runs stop and the rule is still again.

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: ak runs as the
popup over a real seat of tests/fixtures/akseat.py in a person's true-colour terminal
(tests/fixtures/akterm.py) with its motion clock held (`AK_MOTION_CLOCK`).  The count is held
on a run whose record is a FIFO nobody writes until the test lets it go, as
tests/test_key_a_card_counting_on_eight_rows_is_drawn_once.py holds it.  Judges the screen
only at held moments of the clock, never a frame between, and only whole frames: tmux ignores
synchronized updates, so a read can land in a frame half written -- the card's first, larger
than the terminal's buffer, read with the menu's `esc leave` still under it, or a frame's rows
before its light -- for as long as the write pauses there.  So a read counts only once every
update in ak's bytes before it has ended, as tmux's control mode tells them (`wait_rule`).
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.akterm import SERVER, Terminal
from test_key_a_card_counting_on_eight_rows_is_drawn_once import ANSI, COUNTING, NAME, QUESTION
from test_key_new_code_leaves_the_screen_up import HOLD, RELEASE
from test_key_restart_says_restarting import lines

COUNTED = "No runs stop with it"     # the held run's record let go empty: none of the seat's


def plain(rows):
    """The text of rows read with their colours (`coloured`)."""
    return ANSI.sub("", "\n".join(rows))


def whole(rule):
    """Whether the rule's row, read with its colours (`coloured`), shows a light whole: the rule's
    ink, six cells each in a colour of its own (tests/test_moving_lights_are_the_rainbow.py), the
    rule's ink again."""
    inks = ANSI.findall(rule)
    return len(inks) == 8 and inks[0] == inks[-1] and len(set(inks)) == 7


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class CountMovesTheRule(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        Seat(self.home, NAME, screen="claude-working-pane.txt",
             record={"created": int(time.time()) - 900})
        self.clock = self.home.root / "clock"
        self.at(1000.0)
        self.menu = Terminal(self.home, "attach", "--overlay", size=(100, 30),
                             env={"COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock),
                                  "AGENTKIT_SESSION": NAME})
        # a client of the terminal's tmux sizing nothing, told ak's bytes as tmux reads them
        self.tap = subprocess.Popen([REAL_TMUX, "-L", SERVER, "-C", "attach-session", "-f",
                                     "ignore-size", "-t", self.menu.pane], env=self.home.env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.tap.communicate)       # its input ended, it leaves
        while not self.told().startswith(b"%end "):    # attached: told every byte from here on
            pass
        self.written = b""
        self.menu.wait(NAME)
        held = self.home.path / ".agentkit" / "runs" / "20260101-0000-held"
        held.mkdir(parents=True)
        self.record = held / "run.json"
        os.mkfifo(self.record)
        self.addCleanup(self.release)

    def release(self):
        """Every reader held on the record ends, on an empty one."""
        try:
            os.close(os.open(self.record, os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass                # nobody is reading it

    def at(self, seconds):
        """Hold ak's motion clock at `seconds` via an atomic swap."""
        new = self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def coloured(self):
        """The screen's rows, colours and all, from one read: the rule is the second."""
        return self.menu.screen(colours=True).split("\n")

    def wait_rule(self, holds, why, bound=10):
        """The screen's rows (`coloured`) once `holds` them in a whole frame: every update ended
        in ak's bytes told before the read's reply.  tmux's control mode tells each byte it shows
        before any reply showing it, however late the tap reads."""
        deadline = time.monotonic() + bound
        while True:
            self.tap.stdin.write(f"capture-pane -p -e -t {self.menu.pane}\n".encode())
            self.tap.stdin.flush()
            while not (line := self.told()).startswith(b"%begin "):
                if line.startswith(b"%output "):      # each byte under a space or `\` in octal
                    self.written += re.sub(rb"\\(\d{3})", lambda code: bytes([int(code[1], 8)]),
                                           line.split(b" ", 2)[2][:-1])
            rows = []
            while not (line := self.told()).startswith((b"%end ", b"%error ")):
                rows.append(line[:-1].decode())
            if self.written.rfind(HOLD) < self.written.rfind(RELEASE) and holds(rows):
                return rows
            self.assertLess(time.monotonic(), deadline, f"{why}; screen:\n{rows!r}")
            time.sleep(0.05)

    def told(self):
        """The tap's next line, ended by its newline."""
        line = self.tap.stdout.readline()
        self.assertTrue(line, "tmux's control mode ended")
        return line

    def card(self, screen):
        shown = lines(screen)
        return shown[next(n for n, line in enumerate(shown) if QUESTION in line):]

    def test_the_rule_glides_while_the_runs_are_counted(self):
        self.menu.keys("x")
        rows = self.wait_rule(lambda rows: all(text in plain(rows) for text in (
            QUESTION, COUNTING, "esc back")) and "esc leave" not in plain(rows),
            "the card never came up whole, its key line `esc back`")
        shown = plain(rows)
        card, chars, still = self.card(shown), lines(shown)[1], rows[1]
        self.assertEqual(chars, "─" * len(chars))
        self.at(1000.1)                 # the count's clock stands before motion.WAIT
        for _ in range(10):             # frames come on: none lights the rule
            self.assertEqual(self.coloured()[1], still, "the rule lit before motion.WAIT")
            time.sleep(0.05)

        self.at(1000.5)
        first = self.wait_rule(lambda rows: whole(rows[1]),
                               "rule did not light past motion.WAIT")[1]
        self.assertEqual(lines(self.menu.screen())[1], chars)
        self.assertEqual(self.card(self.menu.screen()), card)

        self.at(1001.0)
        self.wait_rule(lambda rows: whole(rows[1]) and rows[1] != first, "rule did not move on")
        self.assertEqual(lines(self.menu.screen())[1], chars)
        self.assertEqual(self.card(self.menu.screen()), card)

        self.release()
        landed = self.wait_rule(lambda rows: COUNTED in plain(rows), "the count never landed")
        self.assertEqual(landed[1], still, "the rule lit beside the landed count")


if __name__ == "__main__":
    unittest.main()
