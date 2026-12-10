"""A seat moved to another harness's model finds its handover block stacked to read from its end in
the order its owner approved on 8 Dec 2026: owner's words, last compaction with everything said
since, where its work stood in ak, its cut turn's calls, then the full conversation for lookup.
Black-box: `AK_BIN`'s popup moves a seat mid-turn from Claude to Grok as
test_key_a_handover_holds_where_the_conversation_stood.py moves one."""

import json
from urllib.parse import quote
import unittest

from fixtures.akbin import REAL_TMUX
from fixtures.hookdrive import Hooks, conversation
import test_key_a_handover_ends_on_what_its_owner_said as owner_said
from test_key_a_handover_ends_on_what_its_owner_said import FIRST, SECOND, THIRD
import test_key_a_handover_holds_what_a_cut_turn_was_doing as cut_turn
from test_key_a_handover_holds_what_a_cut_turn_was_doing import ANSWER, EDIT, stamp
import test_key_a_handover_holds_where_the_conversation_stood as compacted
from test_key_a_handover_holds_where_the_conversation_stood import LATER, SUMMARY
import test_key_a_handover_holds_where_the_seat_s_work_stood as work_stood
from test_key_a_handover_holds_where_the_seat_s_work_stood import STOOD

RECEIPT = "Receipts go out after each upload."


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AHandoverReadsInTheOrderItsOwnerApproved(unittest.TestCase):
    Moved = owner_said.AHandoverEndsOnWhatItsOwnerSaid
    Cut = cut_turn.AHandoverHoldsWhatACutTurnWasDoing
    Work = work_stood.AHandoverHoldsWhereTheSeatSWorkStood
    setUp, record, moved, ends_on = Moved.setUp, Moved.record, Moved.moved, Moved.ends_on
    compacts = compacted.AHandoverHoldsWhereTheConversationStood.compacts
    write, model, ran, ended = Cut.write, Cut.model, Cut.ran, Cut.ended
    says, planned = Work.says, Work.planned

    def test_the_block_reads_from_its_end_in_the_order_its_owner_approved(self):
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.model({"type": "text", "text": ANSWER})
        self.ended(hooks)
        at = self.compacts(SUMMARY)
        hooks.prompt(SECOND, self.seat)
        self.model({"type": "text", "text": RECEIPT})
        self.ended(hooks)
        hooks.prompt(THIRD, self.seat)
        self.ran(("Edit", EDIT))
        project, line = self.planned()
        self.moved("Down", "grok", "│ ❯")
        since = f"**user:** {SECOND}\n\n**opus:** {RECEIPT}\n\n**user:** {THIRD}\n\n"
        self.assertEqual(
            self.ends_on(FIRST, SECOND, THIRD),
            f"## Its conversation on opus\n\n**user:** {FIRST}\n\n**opus:** {ANSWER}\n\n{since}"
            f"## What it did since its owner last wrote\n\nEdit\n{json.dumps(EDIT)}\n\n"
            f"{STOOD}Its project:\n{project}\n\nOpen plan lines:\n{line}\n\n"
            f"## Where it stood when last compacted\n\n### {at}\n{SUMMARY}\n\n"
            f"### Said since\n\n{since}")

    def test_said_since_drops_turns_before_a_later_compaction(self):
        hooks = Hooks(self.home)
        hooks.prompt(FIRST, self.seat)
        self.model({"type": "text", "text": ANSWER})
        self.ended(hooks)
        self.compacts(SUMMARY)
        hooks.prompt(SECOND, self.seat)
        self.model({"type": "text", "text": RECEIPT})
        self.ended(hooks)
        at = self.compacts(LATER)
        hooks.prompt(THIRD, self.seat)
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(
            self.ends_on(FIRST, SECOND, THIRD),
            f"## Its conversation on opus\n\n**user:** {FIRST}\n\n**opus:** {ANSWER}\n\n"
            f"**user:** {SECOND}\n\n**opus:** {RECEIPT}\n\n**user:** {THIRD}\n\n"
            f"## Where it stood when last compacted\n\n### {at}\n{LATER}\n\n"
            f"### Said since\n\n**user:** {THIRD}\n\n")

    def test_a_lone_surrogate_after_compaction_still_moves_the_seat(self):
        at = self.compacts(SUMMARY)
        self.model({"type": "text", "text": f"{RECEIPT}\ud800"})
        self.moved("Down", "grok", "│ ❯")
        self.assertEqual(
            self.handed.read_text(),
            f"## Its conversation on opus\n\n**opus:** {RECEIPT}?\n\n"
            f"## Where it stood when last compacted\n\n### {at}\n{SUMMARY}\n\n"
            f"### Said since\n\n**opus:** {RECEIPT}?\n\n")

    def test_lone_surrogates_in_compaction_calls_and_earlier_owner_words_still_move(self):
        conversation(self.home, self.seat).parent.mkdir(parents=True, exist_ok=True)
        self.write({"type": "user", "timestamp": stamp(),
                    "message": {"role": "user", "content": f"{FIRST}\ud800"}})
        at = self.compacts(f"{SUMMARY}\ud800")
        Hooks(self.home).prompt(SECOND, self.seat)
        self.model({"type": "text", "text": f"{RECEIPT}\ud800"})
        self.ran(("Edit\ud800", EDIT))
        self.moved("Down", "grok", "│ ❯")
        since = f"**user:** {SECOND}\n\n**opus:** {RECEIPT}?\n\n"
        self.assertEqual(
            self.ends_on(f"{FIRST}?", SECOND),
            f"## Its conversation on opus\n\n**user:** {FIRST}?\n\n{since}"
            f"## What it did since its owner last wrote\n\nEdit?\n{json.dumps(EDIT)}\n\n"
            f"## Where it stood when last compacted\n\n### {at}\n{SUMMARY}?\n\n"
            f"### Said since\n\n{since}")
        cwd, grok = self.record()["cwd"], self.record()["conversation"]
        self.home.write(f".grok/sessions/{quote(cwd, safe='')}/{grok}/updates.jsonl",
                        owner_said.line(method="session/update", params={
                            "sessionId": grok, "update": {
                                "sessionUpdate": "user_message_chunk", "_meta": {"promptIndex": 0},
                                "content": {"type": "text", "text": THIRD}}}))
        self.moved("Up", "opus")
        self.ends_on(f"{FIRST}?", SECOND, THIRD)


if __name__ == "__main__":
    unittest.main()
