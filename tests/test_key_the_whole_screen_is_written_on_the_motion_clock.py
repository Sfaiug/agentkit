"""The screen is written whole -- from its top left, `\\x1b[H` -- every TICK (10 s) of the clock
motion is drawn at, never of real time alone: on a clock an answer key holds, a page up past TICK
of real time has a key's draw write only the rows it changed, and once the clock passes TICK the
screen is written whole again.  So a key knows what each whole write answers, a resize's own draw
(tests/test_key_every_screen_comes_up.py) never a periodic one.

Black-box: `AK_BIN`'s `c` in a person's terminal (tests/fixtures/akterm.py), its clock held
through `AK_MOTION_CLOCK`, what its pane is written read from tmux's `pipe-pane`.  Fails against
`/bin/false`.
"""

import re
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal

TICK = 10.0     # seconds: the longest any row goes unwritten (terminal.TICK)
UPDATE = re.compile(rb"\x1b\[\?2026h(.*?)\x1b\[\?2026l", re.S)    # a draw or a frame, finished
SGR = re.compile(rb"\x1b\[[\d;]*m")
LIT = re.compile(r"^› (.*?)(?:  |$)", re.M)        # the name on the row the highlight is on


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheWholeScreenIsWrittenOnTheMotionClock(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.clock, self.raw = self.home.root / "clock", self.home.root / "raw"
        self.raw.touch()        # before pipe-pane's shell opens it, which a read may come before
        self.at(1000)
        self.term = Terminal(self.home, size=(100, 40), env={"AK_MOTION_CLOCK": str(self.clock)})
        piped = self.home.tmux("pipe-pane", "-O", "-t", self.term.pane, f"cat >>{self.raw}",
                               server=SERVER)
        self.assertEqual(piped.code, 0, piped.err)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("esc back")
        self.at(self.now + 1)       # past the page's coming up, short of TICK
        # where the pipe holds the page at rest, its name written out: every write of it coming
        # up, each whole, is before
        self.since = self.past(lambda update: "agentkit · config" in update, 0)

    def at(self, seconds):
        """ak's motion at `seconds` from now on: its clock's file swapped whole, never read half
        written."""
        self.now = seconds
        new = self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def past(self, test, since):
        """Where the pane was written to through its first finished update from byte `since`
        that passes `test`, its colours left out, once one does."""
        deadline = time.monotonic() + 30
        while not (end := next((update.end() for update in UPDATE.finditer(
                self.raw.read_bytes(), since) if test(SGR.sub(b"", update[1]).decode(
                    "utf-8", "replace"))), None)):
            assert time.monotonic() < deadline, f"never written so from byte {since}"
            time.sleep(0.05)
        return end

    def test_the_screen_is_written_whole_once_the_clock_passes_tick(self):
        time.sleep(TICK + 1)        # past TICK of real time, the clock held
        was = LIT.findall(self.term.screen())
        self.term.keys("j")
        name = LIT.findall(self.term.wait(lambda screen: LIT.findall(screen) not in ([], was)))[0]
        self.past(lambda update: f"› {name}" in update, self.since)     # j's draw: no frame's
        self.assertEqual(self.raw.read_bytes()[self.since:].count(b"\x1b[H"), 0,
                         "whole on real time")
        since = self.raw.stat().st_size
        self.at(self.now + TICK)    # the next draw, the key's or the highlight's at rest, whole
        self.term.keys("k")
        self.past(lambda update: "\x1b[H" in update, since)


if __name__ == "__main__":
    unittest.main()
