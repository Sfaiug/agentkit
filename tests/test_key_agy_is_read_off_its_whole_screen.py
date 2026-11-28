"""A tall unsent draft in agy 1.5 reads `draft` and no turn, off the whole capture.

The owner, 25 Nov 2026: "as soon as I start typing it goes to workign, even though I have not
sent anything. Should only swithc to working once I send something."  agy 1.5 draws a draft whole
(1.5.19, 28 Nov 2026: a sixteen-row draft), so reading only the last 15 content rows lost its
opening rule and read a turn in flight.  Both agy 1.5 `draft.typed` rules read the whole capture
after `working.spinner`: a tall draft reads `draft.typed`, idle and not free (an owed line stays
owed, and `ak orch why` shows the draft's rows the tail holds as its evidence), a spinner above a
tall draft still reads `working.spinner`, and an older ruled prompt above an empty composer still
reads `prompt.composer`.  Black-box: the program `AK_BIN` names reads it from outside
(tests/fixtures/akseat.py).
"""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from test_key_a_line_typed_in_agy_is_a_draft import MARK, RULE, SPINNER, TRAY

TALL = [f"  acme row {n}" for n in range(20)]


def reply(count):
    return [f"  \x1b[38;5;153mAcme step {n} done.\x1b[39m" for n in range(count)]


def tail_rows(start, stop):
    return " ".join(f"acme row {n}" for n in range(start, stop))[:160]


DRAFT = ("draft.typed", "idle")
WORKING = ("working.spinner", "working")
IDLE = ("prompt.composer", "idle")
TALL_DRAFT = [RULE, f"{MARK} tell me more", *TALL, RULE]
SCREENS = (
    ("a 21-row draft", TALL_DRAFT, DRAFT, tail_rows(6, 20)),
    ("a 21-row draft over background commands",
     [RULE, f"{MARK} tell me more", *TALL, RULE, *TRAY, RULE], DRAFT, tail_rows(12, 20)),
    ("a 21-row draft under a bare mark",
     [RULE, MARK, "  later text", *TALL, RULE], DRAFT, tail_rows(6, 20)),
    ("a one-row draft under a 30-row reply",
     [*reply(30), RULE, f"{MARK} tell me more", RULE], DRAFT, "tell me more"),
    ("a spinner over a 21-row draft", [SPINNER, *TALL_DRAFT], WORKING, None),
    ("an older ruled prompt above an empty composer",
     [RULE, f"{MARK} old prompt", RULE, *reply(20), RULE, MARK, RULE], IDLE, None),
)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AgyIsReadOffItsWholeScreen(unittest.TestCase):
    def test_each_screen_reads_draft_working_or_prompt_with_tail_evidence(self):
        self.assertEqual(len(TRAY), 5)
        for name, rows, reading, evidence in SCREENS:
            with self.subTest(name), Home() as home:
                akconfig.write(home, ["gemini"])
                Seat(home, "acme", model="gemini", composer=">", screen="\n".join(rows) + "\n")
                done = home.ak("orch", "why", "acme")
                self.assertEqual(done.code, 0, done.err)
                data = json.loads((home.path / ".agentkit/state/seat-acme.json").read_text())
                self.assertEqual((data.get("rule"), data.get("word")), reading)
                if evidence is not None:
                    self.assertEqual(data.get("state"), "draft")
                    self.assertIn(f"evidence:  {evidence}", done.out)

    @unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
    def test_a_tall_draft_is_not_free_and_holds_an_owed_line_back(self):
        with Home() as home:
            fakeadapter.install(home, antigravity="pass")
            akconfig.write(home, ["gemini"])
            seat = Seat(home, "acme", model="gemini", composer=">",
                        screen="\n".join(TALL_DRAFT) + "\n")
            owed = [{"line": "/effort high", "switch": True, "pane": seat.pane, "id": "1"}]
            home.write(".agentkit/state/seat-acme.json", {"owed_lines": owed})
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            self.assertEqual(seat.lines(), [])
            data = json.loads((home.path / ".agentkit/state/seat-acme.json").read_text())
            self.assertEqual((data.get("state"), data.get("rule")), ("draft", "draft.typed"))
            self.assertEqual(data.get("owed_lines"), owed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
