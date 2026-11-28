"""A spinner over agy 1.5's queue or composer is a turn in flight, however tall they stand.

The owner, 26 Nov 2026, on an Antigravity seat whose turn was running: "the session should not be
idle, btu working".  agy 1.5 caps neither its queued messages nor its composer (1.5.19, 28 Nov
2026: fourteen queued one-row messages, a sixteen-row draft), and ak types its run notices into a
working seat as queued messages of several rows, so the spinner stood above the rows a screen rule
reads and the seat read idle mid-turn.  The spinner is read anywhere above, its rows unbroken down
to the composer ending the screen: one higher up in a reply, over an older ruled prompt, or a
`▸ Thought` row over a reply, is still no turn.  Each screen is drawn with agy 1.5's colours, in a
seat nobody is in.  Black-box: the program `AK_BIN` names reads it from outside
(tests/fixtures/akseat.py).
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from test_key_a_line_typed_in_agy_is_a_draft import MARK, RULE, SPINNER, TIP

MUTED, PLAIN = "\x1b[38;2;126;134;173m", "\x1b[39m"
SEND = " (alt+m to send immediately)"


def queued(*rows):
    """A queued message's rows as agy 1.5 draws them, the last naming its key."""
    *head, last = rows
    return [f"{MUTED}{row}{PLAIN}" for row in (*head, last + SEND)]


def reply(count):
    return [f"  \x1b[38;5;153mAcme step {n} done.{PLAIN}" for n in range(count)]


COMPOSER = [RULE, MARK, RULE]
WORKING, IDLE = ("working.spinner", "working"), ("prompt.composer", "idle")
SCREENS = (
    ("fourteen queued messages",
     [SPINNER, *(row for n in range(1, 15) for row in queued(f"▸ queued note {n}")), *COMPOSER],
     WORKING),
    ("one queued message of 21 rows",
     [SPINNER, *queued("▸ queued note 1", *(f"  acme row {n}" for n in range(20))), *COMPOSER],
     WORKING),
    ("a draft of 21 rows",
     [SPINNER, RULE, f"{MARK} tell me more", *(f"  acme row {n}" for n in range(20)), RULE],
     WORKING),
    ("a tip", [SPINNER, TIP, *COMPOSER], WORKING),
    ("a spinner over a reply", [SPINNER, *reply(20), *COMPOSER], IDLE),
    ("a thought over a reply",
     [f"\x1b[38;5;110m▸ Thought for 5s, 264 tokens{PLAIN}", *reply(3), *COMPOSER], IDLE),
    ("a spinner over an older prompt",
     [SPINNER, RULE, f"{MARK} old prompt", RULE, *reply(5), *COMPOSER], IDLE),
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASpinnerOverATallAgyComposerIsATurn(unittest.TestCase):
    def test_only_a_spinner_over_the_live_composer_reads_working(self):
        for name, rows, reading in SCREENS:
            with self.subTest(name), Home() as home:
                akconfig.write(home, ["gemini"])
                Seat(home, "acme", model="gemini", composer=">", screen="\n".join(rows) + "\n")
                done = home.ak("orch", "why", "acme")
                self.assertEqual(done.code, 0, done.err)
                data = json.loads((home.path / ".agentkit/state/seat-acme.json").read_text())
                self.assertEqual((data.get("rule"), data.get("word")), reading)


if __name__ == "__main__":
    unittest.main(verbosity=2)
