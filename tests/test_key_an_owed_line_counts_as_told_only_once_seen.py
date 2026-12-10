"""An owed line counts as told off an empty composer only once ak gave it its Enter.

After a refused turn, Claude Code 2.1.337 reads typed keys in 5-70 ms, so its terminal holds
nothing unread, while it still draws its composer empty for 100-240 ms at 100x30, past 0.5-1 s
on narrower or busy panes, and over 8 s on 9 Dec 2026.  The first pass withheld the line's
Enter after SENT_WAIT and kept its mark; the next took that empty composer as delivery, logging
`told` for a line still unsent and typing the move's next line onto it.  Now a mark's empty
composer is the line delivered only once a pass of it sent the line its Enter or answered what
its harness asked; one with neither UNSEEN_FOR (five minutes) after it went in is typed again.

Black-box: `AK_BIN` ticks through tests/fixtures/akbin.py over a seat of tests/fixtures/akseat.py
drawing the measured refusal screen (`You're out of usage credits` over dim `Once fixed, resend
your message`), on the injected clock `AK_OWED_CLOCK` (tests/fixtures/clock.py).  Judged by the
tick's log, what the pane took and what the seat's record holds.
"""

import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

SEAT = "acme-fix"
MODEL, EFFORT = "/model claude-opus-5-5", "/effort max"
CARD = "claude-switch-model-card-pane.txt"
NOW = 1_800_000_000
UNSEEN_FOR = 300
WARN = f"WARN {SEAT}: its composer does not read as the line typed, so no Enter: {MODEL}"
RULE = "─" * 100
# The measured refusal screen: `akpane.py` draws a draft only on a row opening on its composer
# mark, so a leading SGR code (`\x1b[39m`) keeps the line typed undrawn, its terminal read, while
# ak still reads an empty composer whose placeholder is dim (`\x1b[2m`).
_REFUSAL = "\n".join([
    "",
    "  ⎿  You're out of usage credits",
    *([""] * 23),
    "                                                                                  ● high · /effort",
    RULE,
    "{composer}",
    RULE,
    "  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← for agents",
])
UNDRAWN = _REFUSAL.format(composer="\x1b[39m❯ \x1b[2mOnce fixed, resend your message\x1b[0m")
DRAWN = _REFUSAL.format(composer="❯ \x1b[2mOnce fixed, resend your message\x1b[0m")


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AnOwedLineCountsAsToldOnlyOnceSeen(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, ["opus", "fable"], workers=["opus"])
        clock.standing(self.home, "AK_OWED_CLOCK", NOW)
        self.seat = Seat(self.home, SEAT, model="fable", screen=UNDRAWN, asks={"/model ": CARD})
        self.home.write(f".agentkit/state/seat-{SEAT}.json", {"owed_lines": [
            {"id": str(at), "line": line, "pane": self.seat.pane, "switch": True}
            for at, line in enumerate((MODEL, EFFORT), 1)]})

    def owed(self):
        path = self.home.path / f".agentkit/state/seat-{SEAT}.json"
        return json.loads(path.read_text()).get("owed_lines")

    def tick(self):
        done = self.home.tick()
        self.assertEqual(done.code, 0, done.out + done.err)
        return done.out

    def told(self, out, line):
        return [row for row in out.splitlines() if f"told {SEAT}: {line}" in row]

    def first_tick_types_the_model_line_alone_and_tells_nothing(self):
        out = self.tick()
        self.assertEqual([row for row in out.splitlines() if "no Enter" in row], [WARN])
        self.assertEqual(self.told(out, MODEL), [])
        self.assertEqual(self.told(out, EFFORT), [])
        self.assertEqual(self.seat.typed(), MODEL)
        self.assertEqual(self.seat.lines(), [])
        return out

    def test_an_undrawn_line_gets_its_enter_once_drawn_then_its_card_and_effort(self):
        first = self.first_tick_types_the_model_line_alone_and_tells_nothing()

        self.seat.show(DRAWN)
        second = self.tick()
        self.assertEqual(self.seat.lines(), [MODEL, EFFORT])
        self.assertEqual(self.seat.typed(), MODEL + "\r1" + EFFORT + "\r")
        self.assertEqual(len(self.told(first + second, MODEL)), 1, first + second)
        self.assertEqual(len(self.told(first + second, EFFORT)), 1, first + second)
        self.assertIsNone(self.owed())

    def test_a_line_cleared_unsent_is_typed_again_past_unseen_for_and_told_once(self):
        first = self.first_tick_types_the_model_line_alone_and_tells_nothing()

        self.home.tmux("send-keys", "-t", self.seat.pane, "C-u")
        deadline = time.monotonic() + 30
        while not self.seat.typed().endswith("\x15"):
            self.assertLess(time.monotonic(), deadline, repr(self.seat.typed()))
            time.sleep(0.05)
        self.seat.show(DRAWN)

        clock.standing(self.home, "AK_OWED_CLOCK", NOW + UNSEEN_FOR - 1)
        early = self.tick()
        self.assertEqual(self.seat.typed(), MODEL + "\x15")
        self.assertEqual(self.told(early, MODEL), [])

        clock.standing(self.home, "AK_OWED_CLOCK", NOW + UNSEEN_FOR)
        second = self.tick()
        self.assertEqual(self.seat.lines(), [MODEL, EFFORT])
        self.assertEqual(self.seat.typed(), MODEL + "\x15" + MODEL + "\r1" + EFFORT + "\r")
        self.assertEqual(len(self.told(first + early + second, MODEL)), 1, first + early + second)
        self.assertEqual(len(self.told(first + early + second, EFFORT)), 1, first + early + second)
        self.assertIsNone(self.owed())


if __name__ == "__main__":
    unittest.main(verbosity=2)
