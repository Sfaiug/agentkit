"""A seat moved to another harness's model mid-turn finds, in its handover file, every tool call
made since its owner's last word across any line ak typed into the seat since, or every call where
the owner has not written.  Black-box: `AK_BIN`'s popup moves a seat from Claude to Grok as
test_key_a_handover_holds_what_a_cut_turn_was_doing.py moves one, ak's lines staged as
test_key_a_handover_ends_on_what_its_owner_said.py stages its `AK_LINE`."""

import json
import time
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import Hooks, conversation
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import (
    AK_LINE, ASKED, CARD, FIRST, QUESTION, SEAT)
import test_key_a_handover_holds_what_a_cut_turn_was_doing as cut_turn
from test_key_a_handover_holds_what_a_cut_turn_was_doing import (
    ANSWER, EDIT, LISTED, RUN, stamp)

AK_SECOND = "run 20261210-1000-fix-api finished, decide the next step"
DID = "## What it did since its owner last wrote\n\n"
SAID = "## Its conversation on opus\n\n"


def calls_text(*calls):
    return DID + "".join(f"{tool}\n{json.dumps(args)}\n\n" for tool, args in calls)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ACutTurnsHandoverHoldsWhatWasDoneSinceTheOwnerLastWrote(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    Cut = cut_turn.AHandoverHoldsWhatACutTurnWasDoing
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on
    write, model, ran, ended = Cut.write, Cut.model, Cut.ran, Cut.ended

    def ak_says(self, hooks, text, after):
        path = self.home.path / f".agentkit/state/input-{SEAT}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as kept:
            kept.write(json.dumps({
                "at": time.time(), "text": text, "source": "ak", "harness": "claude",
                "conversation": self.seat.record["conversation"], "after": after}) + "\n")
        hooks.prompt(text, self.seat)

    def test_ak_lines_after_the_owner_keep_every_call_since_the_owner_wrote(self):
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.ran(("Bash", LISTED))
        self.model({"type": "text", "text": ANSWER})
        self.ended(hooks)
        self.ak_says(hooks, AK_LINE, 1)
        self.ran(("Bash", RUN), ("Edit", EDIT))
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(
            self.ends_on(FIRST), f"{SAID}**user:** {FIRST}\n\n**opus:** {ANSWER}\n\n"
            f"**user:** {AK_LINE}\n\n{calls_text(('Bash', LISTED), ('Bash', RUN), ('Edit', EDIT))}")

    def test_a_card_the_owner_answered_ends_the_calls_before_it(self):
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.ran(("Bash", LISTED))
        self.write(
            {"type": "assistant", "timestamp": stamp(1), "message": {"role": "assistant",
             "content": [{"type": "tool_use", "id": "toolu_card", "name": "AskUserQuestion",
                          "input": ASKED}]}},
            {"type": "user", "timestamp": stamp(2), "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_card", "content": "answered"}]},
             "toolUseResult": {**ASKED, "answers": {QUESTION: "Upload"}}})
        self.ran(("Bash", RUN), ahead=3)
        self.model({"type": "text", "text": ANSWER}, ahead=3)
        self.ended(hooks)
        self.ak_says(hooks, AK_LINE, 1)
        self.ran(("Edit", EDIT), ahead=4)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(
            self.ends_on(FIRST, CARD), f"{SAID}**user:** {FIRST}\n\n**opus:** {ANSWER}\n\n"
            f"**user:** {AK_LINE}\n\n{calls_text(('Bash', RUN), ('Edit', EDIT))}")

    def test_with_no_word_of_its_owner_it_holds_every_call(self):
        hooks = Hooks(self.home)
        self.ak_says(hooks, AK_LINE, 0)
        self.ran(("Bash", LISTED))
        self.ended(hooks)
        self.ak_says(hooks, AK_SECOND, 1)
        self.ran(("Edit", EDIT))
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.handed.read_text(), f"{SAID}**user:** {AK_LINE}\n\n"
                         f"**user:** {AK_SECOND}\n\n{calls_text(('Bash', LISTED), ('Edit', EDIT))}")

    def test_an_owner_word_in_an_earlier_conversation_keeps_only_calls_after_it(self):
        prev = "00000000-0000-0000-0000-000000000001"
        path = conversation(self.home, self.seat).with_name(f"{prev}.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "user", "timestamp": stamp(-10),
                                    "message": {"role": "user", "content": FIRST}}) + "\n")
        self.home.write(f".agentkit/state/session-{SEAT}.json", {**self.record(), "left": [
            {"harness": "claude", "conversation": prev, "cwd": str(self.seat.cwd), "account": None}]})
        hooks = Hooks(self.home)
        self.ak_says(hooks, AK_LINE, 0)
        self.ran(("Bash", LISTED), ahead=-20)
        self.ran(("Edit", EDIT), ahead=1)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(self.ends_on(FIRST),
                         f"{SAID}**user:** {AK_LINE}\n\n{calls_text(('Edit', EDIT))}")


if __name__ == "__main__":
    unittest.main()
