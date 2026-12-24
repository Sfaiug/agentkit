"""A seat moved to another harness's model finds every message and answer of its owner's, whole,
at the end of its handover file: a long file is read in part, and what they asked early was not.
Black-box: `AK_BIN`'s menu moves a seat on its `c` page from Claude to Grok and back, its harness
fakes, its conversations written as tests/fixtures/hookdrive.py and Grok Build 1.0.46 write them."""

from datetime import datetime, timedelta, timezone
import json
import re
import shlex
import sys
import time
from pathlib import Path
from urllib.parse import quote
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import FIXTURES, PANE, Seat
from fixtures.akterm import models_page
from fixtures.hookdrive import Hooks, conversation
from test_key_fetch_inbox import Mac, publish
from test_key_seat_switches_in_place import KEYS, OFFLINE, SEAT, key_line, rows

FIRST = "Add a retry button to the upload page."
AK_LINE = "Go on with the plan's open lines."
QUESTION = "Which page gets the button first?"
OPTIONS = [{"label": "Upload", "description": "where the files go"},
           {"label": "Settings", "description": ""}]
ASKED = {"questions": [{"question": QUESTION, "options": OPTIONS}]}
SECOND = "Also email me a receipt after every upload.\n\n\n"     # two blank lines, kept
THIRD = "And keep the receipts a year."
LAST = "/srv/acme/logo.png is the logo to use."     # a path, no command
# the card as the done check shows it: the seat's question and choices, then the owner's pick
CARD = (f"The seat asked on its question card: {QUESTION}\n- Upload: where the files go\n"
        "- Settings\n\nThe owner answered:\nUpload\n")
OWNER = "\n## What your owner said\n\n"     # a line of its own
WHEN = re.compile(r"^### \d{4}-\d\d-\d\d \d\d:\d\d\n", re.M)


def line(later=0, **entry):     # a conversation's line written now, or `later` by so many seconds
    at = datetime.now(timezone.utc) + timedelta(seconds=later)
    return json.dumps({**entry, "timestamp": at.isoformat(timespec="milliseconds")
                       .replace("+00:00", "Z")}) + "\n"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverEndsOnWhatItsOwnerSaid(unittest.TestCase):
    def setUp(self):
        self.home = home = Home(outside_tmp=True)
        self.addCleanup(home.close)
        grok = fakeadapter.install(home, claude="pass", grokbuild="pass")["grokbuild"]
        screen = home.write("grok.txt", (FIXTURES / "grok-prompt-pane.txt").read_text())
        grok.answer("interactive", shlex.join([sys.executable, str(PANE), str(screen),
                                               str(screen.with_suffix(".typed")), "│ ❯"]))
        akconfig.write(home, ["opus", "grok"], workers=["opus"])
        self.seat = Seat(home, SEAT, model="opus")
        # as wide and tall as Grok's screen, which a narrower pane wraps
        home.tmux("resize-window", "-t", f"={SEAT}:", "-x", "118", "-y", "40")
        self.handed = home.path / ".agentkit/state" / f"handover-{SEAT}.md"
        self.term = models_page(self, home, SEAT, env={"NO_COLOR": "1", **OFFLINE})
        self.term.wait(lambda screen: key_line(screen) == KEYS and "› Opus 5.5" in screen)

    def record(self):
        return json.loads((self.home.path / f".agentkit/state/session-{SEAT}.json").read_text())

    def moved(self, key, model, composer=""):
        """Restarted on `model`, its mark `key` away, once its new harness shows `composer`."""
        self.term.keys(key, "Space")
        self.term.wait(lambda screen: "  × Restart" in rows(screen))
        self.term.keys("Down", "Enter")
        self.term.wait(lambda _: self.record()["orchestrator"] == model and composer in
                       self.home.tmux("capture-pane", "-p", "-t", f"={SEAT}:").out)
        self.term.wait(lambda screen: key_line(screen) == KEYS)

    def said_on_claude(self):
        """Two messages, ak's line between, then a card answered, each after the last's hook."""
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.home.write(f".agentkit/state/input-{SEAT}.jsonl", json.dumps({
            "at": time.time(), "text": AK_LINE, "source": "ak", "harness": "claude",
            "conversation": self.seat.record["conversation"], "after": 1}) + "\n")
        hooks.prompt(AK_LINE, self.seat)
        hooks.prompt(SECOND, self.seat)
        self.card_answered()

    def card_answered(self):
        with conversation(self.home, self.seat).open("a") as kept:
            kept.write(line(type="assistant", message={"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_card", "name": "AskUserQuestion",
                 "input": ASKED}]}))
            kept.write(line(type="user", message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_card", "content": "answered"}]},
                toolUseResult={**ASKED, "answers": {QUESTION: "Upload"}}))

    def ends_on(self, *said):
        """What the handover file holds before its last line `## What your owner said`, after
        which it holds `said` alone, each after a line of when, as given."""
        before, _, owner = self.handed.read_text().rpartition(OWNER)
        self.assertEqual(WHEN.split(owner), ["", *(f"{text}\n\n" for text in said)])
        return before + "\n"       # the end of the line before it, which OWNER holds

    def test_moved_it_ends_on_every_word_of_its_owner_whole(self):
        self.said_on_claude()
        self.moved("Down", "grok", "│ ❯")      # its turn in flight, on the card it asked
        self.assertEqual(self.ends_on(FIRST, SECOND, CARD), "## Its conversation on opus\n\n"
                         + "".join(f"**user:** {text}\n\n" for text in (FIRST, AK_LINE, SECOND)))

    def test_its_rulebook_names_the_raw_transcript_of_the_conversation_it_left(self):
        self.said_on_claude()
        left = conversation(self.home, self.seat)
        self.moved("Down", "grok", "│ ❯")
        rules = (self.home.path / f".agentkit/state/rulebook-{SEAT}.md").read_text()
        self.assertIn(f"\nEach command run before the move is, with its output, in {left}: ", rules)

    def test_moved_back_it_ends_on_every_message_once_the_last_one_last(self):
        self.said_on_claude()
        self.moved("Down", "grok", "│ ❯")
        cwd, grok = self.record()["cwd"], self.record()["conversation"]
        self.home.write(f".grok/sessions/{quote(cwd, safe='')}/{grok}/updates.jsonl", line(
            method="session/update", params={"sessionId": grok, "update": {
                "sessionUpdate": "user_message_chunk", "_meta": {"promptIndex": 0},
                "content": {"type": "text", "text": THIRD}}}))
        self.moved("Up", "opus")
        self.ends_on(FIRST, SECOND, CARD, THIRD)

    def test_what_claude_still_held_in_its_queue_comes_last(self):
        self.said_on_claude()
        notice, composer = "<task-notification>done", "Back in the composer."
        with conversation(self.home, self.seat).open("a") as kept:
            def wrote(**entry):     # after the card: one millisecond for both has no order
                kept.write(line(later=1, **entry))

            def queued(change, text=None):
                wrote(type="queue-operation", operation=change, **({"content": text} if text else {}))
            queued("enqueue", notice)
            queued("enqueue", THIRD)
            queued("enqueue", FIRST)
            # its process ended with these; the one resuming it starts with none, and is sent FIRST again
            queued("enqueue", FIRST)
            queued("dequeue")
            wrote(type="user", message={"role": "user", "content": FIRST})
            queued("enqueue", AK_LINE + " (scheduled)")     # by Claude, for itself
            queued("dequeue")
            wrote(type="user", isMeta=True,
                  message={"role": "user", "content": AK_LINE + " (scheduled)"})
            for text, left in ((SECOND, "remove"), (composer, "popAll"), ("/theme dark", "dequeue")):
                queued("enqueue", text)
                queued(left, text if left != "dequeue" else None)
            queued("enqueue", LAST)
            queued("enqueue", notice)
            queued("enqueue")       # a picture alone: no words
        self.moved("Down", "grok", "│ ❯")
        never = r"### \S+ \S+ · sent while opus worked, which never read it\n"
        self.assertRegex(self.handed.read_text(), rf"{re.escape(CARD)}\n\n### \S+ \S+\n{FIRST}\n\n"
                         rf"{never}{THIRD}\n\n{never}{LAST}\n\n$")

    def test_it_says_where_each_file_its_owner_pasted_from_their_mac_is(self):
        shot, plan = "/var/folders/ab/T/Screenshot 2026-11-03 at 10.45.04.png", "/Users/acme/plan.pdf"
        asked, waiting = f"Like {shlex.quote(shot)} please.", f"Then as in {plan}"
        mac = Mac(self.home, lambda inbox, ident: publish(inbox, f"{ident}.png", "pixels"))
        self.addCleanup(mac.stop.set)
        mac.start()
        Hooks(self.home).prompt(asked, self.seat, session_id=self.record()["conversation"])
        with conversation(self.home, self.seat).open("a") as kept:      # never read, so never fetched
            kept.write(line(later=1, type="queue-operation", operation="enqueue", content=waiting))
        self.moved("Down", "grok", "│ ❯")
        owner = self.handed.read_text().rpartition(OWNER)[2]
        copy = re.search(rf"\n{re.escape(asked)}\n\nak: {re.escape(shot)} is at (.+)\n\n", owner)
        self.assertEqual(Path(copy[1]).read_text(), "pixels")
        self.assertIn(f"\n{waiting}\n\nak: {plan} is on the Mac: ak fetch {plan}\n\n", owner)

    def test_moved_with_only_a_card_answered_it_ends_on_that_answer(self):
        # its conversation holds no message of its owner's, one card
        conversation(self.home, self.seat).parent.mkdir(parents=True, exist_ok=True)
        self.card_answered()
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(CARD), "## Its conversation on opus\n\n")

    def test_moved_before_anyone_wrote_to_it_hands_on_nothing(self):
        self.moved("Down", "grok", "│ ❯")
        self.assertFalse(self.handed.exists())


if __name__ == "__main__":
    unittest.main()
